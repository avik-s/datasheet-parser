"""Page routing, extraction and bounded validation fallback."""

import re
import time
import os
from pathlib import Path

import pymupdf

from datasheet_parser.engines.extractors import DoclingEngine, OCREngine, text_extract
from datasheet_parser.engines.pages import read_pages
from datasheet_parser.part_binding import (bind_candidates, document_identity_parts,
                                           has_unbound_variant_candidates, normalize_part)
from datasheet_parser.specs import (Page, normalize, parse_number, table_labels_for,
                                    validate_candidates)

ROUTES = ("text", "layout", "ocr")
FIXED_ROUTES = (*ROUTES, "paddle", "vision")
EXECUTION_MODES = ("minimum_cost", "minimum_latency", "balanced", "maximum_accuracy")
VISION_POLICY = {
    "minimum_cost": {"max_pages": 0, "timeout_seconds": 0},
    "minimum_latency": {"max_pages": 1, "timeout_seconds": 6},
    "balanced": {"max_pages": 2, "timeout_seconds": 20},
    "maximum_accuracy": {"max_pages": 5, "timeout_seconds": 30},
}


class ExtractionFailure(RuntimeError):
    def __init__(self, message, attempts, pages):
        super().__init__(message)
        self.attempts = attempts
        self.pages = pages


def deterministic_route(features: dict[str, float]) -> str:
    if features["text_density"] <= .001:
        if features["image_coverage"] > .01:
            return "ocr"
        if features["drawing_density"] > .12:
            return "layout"
        return "text"
    if features["text_density"] < .5 and features["image_coverage"] > .6:
        return "ocr"
    if features["drawing_density"] > .12:
        return "layout"
    return "text"


def likely_corrupted_text(text: str) -> bool:
    """Detect common broken PDF font encodings in otherwise dense text."""
    letters = [char for char in text if char.isalpha()]
    extended_latin = sum("\u0100" <= char <= "\u024f" for char in letters)
    if len(letters) >= 40 and extended_latin / len(letters) > .4:
        return True
    label_groups = {
        "speed": {"speed", "speeed"},
        "rated": {"rated", "retad"},
        "voltage": {"voltage", "votage"},
        "current": {"current", "cerrutn"},
        "nominal": {"nominal", "nomnila"},
        "torque": {"torque"},
        "length": {"length", "lenght"},
        "width": {"width"},
        "height": {"height"},
        "force": {"force"},
        "stroke": {"stroke"},
        "temperature": {"temperature", "temp"},
    }
    known_labels = {word for variants in label_groups.values() for word in variants}
    for line in text.splitlines():
        recovered = set()
        for chunk in re.split(r"\s{2,}|[·•|/,:;()\[\]]+", line):
            tokens = re.findall(r"[A-Za-z]+", chunk)
            compact = "".join(tokens).lower()
            if len(tokens) >= 2 and any(len(token) <= 2 for token in tokens) and compact in known_labels:
                recovered.add(compact)
        labels = {label for label, variants in label_groups.items() if recovered & variants}
        if len(labels) >= 2:
            return True
    return False


def restrict_variant_vision_candidates(candidates: dict, local_candidates: dict, schema: dict,
                                       selected_part: str | None) -> dict:
    """Tie vision proposals on multi-part documents to local evidence for the selected part."""
    if not selected_part:
        return {}
    selected_key = normalize_part(selected_part)
    restricted = {}
    for name, proposals in candidates.items():
        unit = schema["properties"][name].get("x-unit")
        matching = []
        for proposal in proposals:
            proposed_value = proposal.value
            if (isinstance(proposed_value, str)
                    and schema["properties"][name].get("type") in ("number", ["number", "null"])):
                try:
                    proposed_value = parse_number(proposed_value)
                except ValueError:
                    continue
            try:
                proposal_unit = proposal.unit.strip() if isinstance(proposal.unit, str) else proposal.unit
                proposed_value = normalize(proposed_value, proposal_unit, unit)
            except (ValueError, TypeError):
                continue
            for local in local_candidates.get(name, []):
                source = local.source
                if not source or normalize_part(source.part) != selected_key:
                    continue
                try:
                    local_value = normalize(local.value, local.unit, unit)
                except (ValueError, TypeError):
                    continue
                if local_value == proposed_value:
                    matching.append(local)
        if matching:
            restricted[name] = matching
    return restricted


class Pipeline:
    def __init__(self):
        self.ocr = OCREngine()
        self.layout = DoclingEngine()
        self.vision = None

    def run(self, path: Path, schema: dict, fixed: str | None = None,
            selected_part: str | None = None, mode: str = "minimum_cost",
            cache_dir: Path | None = None, max_pages: int | None = None) -> dict:
        if fixed is not None and fixed not in FIXED_ROUTES:
            raise ValueError("Unknown route.")
        if mode not in EXECUTION_MODES:
            raise ValueError("Unknown execution mode.")
        page_limit = 30 if max_pages is None else max_pages
        if page_limit < 1:
            raise ValueError("Page limit must be positive.")
        started = time.perf_counter()
        # Both policies see the same native word geometry and render on demand.
        with pymupdf.open(path) as document:
            source_page_count = len(document)
        pages = read_pages(path, lazy_images=True, max_pages=page_limit)
        document_parts = document_identity_parts([page.text for page in pages])
        read_seconds = time.perf_counter() - started
        merged = {name: [] for name in schema["properties"]}
        evidence_pages = []
        attempts = []
        prefer_supported = not fixed or fixed == "vision"
        mandatory = set(schema.get("required", []))
        mandatory.update(name for name, prop in schema["properties"].items() if prop.get("x-required"))
        vision_suggestions = []
        vision_calls = 0
        vision_cache_hits = 0
        vision_cost = 0.0
        vision_budget_spent = 0.0
        vision_cost_reported = True
        vision_model = None
        unbound_variant_fields = set()
        try:
            paid_budget = max(0.0, float(os.getenv("SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD", "0")))
        except ValueError:
            paid_budget = 0.0

        def record_vision_reply(reply, results, page_number):
            nonlocal vision_model, vision_calls, vision_cache_hits
            nonlocal vision_cost, vision_budget_spent, vision_cost_reported
            vision_model = reply.model
            for item in reply.items:
                result = results.get(item.name)
                if item.value is not None and (not result or result.value is None or result.issues):
                    vision_suggestions.append({
                        **item.as_dict(page_number),
                        "model": reply.model,
                        "reason": "The value could not be verified against local page evidence.",
                    })
            if reply.cached:
                vision_cache_hits += 1
                return
            vision_calls += 1
            cost = reply.usage.get("cost_usd")
            if cost is None:
                vision_cost_reported = False
                vision_budget_spent += reply.usage.get("budget_estimate_usd", 0.0)
            else:
                vision_cost += cost
                vision_budget_spent += cost

        def record_vision_error(error):
            nonlocal vision_calls, vision_cost_reported
            if getattr(error, "request_sent", False):
                vision_calls += 1
                vision_cost_reported = False

        for page in pages:
            corrupted = likely_corrupted_text(page.primary_text or page.text)
            page.features["corrupted_text"] = corrupted
            if fixed:
                route = fixed
            else:
                route = "ocr" if corrupted else deterministic_route(page.features)
            if not fixed and route == "layout":
                route = "text"
            # Each page takes one native or explicitly forced route.
            evidence_page = page
            ocr_result = None
            auxiliary = []

            def read_ocr(hidden=False, force_paddle=False):
                nonlocal ocr_result
                if ocr_result is None:
                    started = time.perf_counter()
                    try:
                        if force_paddle:
                            ocr_result = self.ocr.extract(page, schema, force_paddle=True)
                        else:
                            ocr_result = self.ocr.extract(page, schema)
                    finally:
                        if hidden:
                            auxiliary.append({"route": "ocr", "seconds": time.perf_counter() - started})
                return ocr_result

            start = time.perf_counter()
            auxiliary = []
            route_usage = {}
            route_model = None
            route_cached = False
            candidates = {}
            try:
                if route == "text":
                    candidates = text_extract(evidence_page, schema)
                elif route == "layout":
                    candidates, extracted = self.layout.extract(path, page, schema)
                    cells = {**evidence_page.table_cells, **extracted.table_cells}
                    evidence_page = Page(page.number, evidence_page.text + "\n" + extracted.text,
                                         page.image, page.width, page.height, page.features)
                    evidence_page.table_cells = cells
                elif route == "ocr":
                    candidates, extracted = read_ocr()
                    cells = evidence_page.table_cells
                    evidence_page = Page(page.number, evidence_page.text + "\n" + extracted.text,
                                         page.image, page.width, page.height, page.features)
                    evidence_page.table_cells = cells
                elif route == "paddle":
                    candidates, extracted = read_ocr(force_paddle=True)
                    cells = evidence_page.table_cells
                    evidence_page = Page(page.number, evidence_page.text + "\n" + extracted.text,
                                         b"", page.width, page.height, page.features)
                    evidence_page.table_cells = cells
                elif route == "vision":
                    if evidence_page.text.strip():
                        local_candidates = text_extract(evidence_page, schema)
                    else:
                        try:
                            _, extracted = read_ocr(hidden=True)
                            evidence_page = Page(page.number, extracted.text, page.image,
                                                 page.width, page.height, page.features)
                        except Exception as ocr_error:
                            attempts.append({"page": page.number, "route": "ocr",
                                             "seconds": sum(item["seconds"] for item in auxiliary),
                                             "features": page.features,
                                             "error": str(ocr_error)[:500]})
                        local_candidates = text_extract(evidence_page, schema)
                    if self.vision is None:
                        from datasheet_parser.engines.vision import OpenRouterVisionEngine
                        self.vision = OpenRouterVisionEngine()
                    field_names = list(schema["properties"])
                    reply = self.vision.extract(
                        page, schema, field_names, selected_part=selected_part,
                        cache_dir=cache_dir,
                        remaining_budget_usd=max(0.0, paid_budget - vision_budget_spent),
                    )
                    route_usage = reply.usage
                    route_model = reply.model
                    route_cached = reply.cached
                    candidates = {item.name: [item.candidate(page.number)] for item in reply.items}
                    if len(document_parts) > 1 and selected_part:
                        candidates = restrict_variant_vision_candidates(
                            candidates, local_candidates, schema, selected_part)
                else:
                    raise ValueError("Unknown route.")
                # Scanned pages reveal their product identity only after
                # OCR. Resolve it before selected-part binding, or the
                # binding step discards every candidate on that page.
                if not document_parts and evidence_page.text.strip():
                    document_parts = document_identity_parts([evidence_page.text])
                unbound_variant_fields.update(
                    name for name, values in candidates.items()
                    if has_unbound_variant_candidates({name: values})
                )
                candidates = {
                    name: [candidate for candidate in values
                           if (candidate.source is None and route == "vision") or
                           (candidate.source and candidate.source.page == page.number)]
                    for name, values in candidates.items() if name in schema["properties"]
                }
                candidates = bind_candidates(candidates, document_parts, selected_part,
                                             pages=[evidence_page], document_pages=pages)
                results = validate_candidates(schema, candidates, [evidence_page],
                                              prefer_supported=prefer_supported)
                if route == "vision":
                    record_vision_reply(reply, results, page.number)
                accepted = {name: candidates[name] for name, result in results.items()
                            if result.value is not None and not result.issues}
                attempts.append({"page": page.number, "route": route,
                                 "seconds": time.perf_counter() - start,
                                 "accepted": len(accepted),
                                 "features": page.features,
                                 "auxiliary": auxiliary,
                                 "proposals": {name: [c.model_dump() for c in values]
                                               for name, values in candidates.items() if values},
                                 "validation_issues": {name: item.issues for name, item in results.items()
                                                       if item.issues and candidates.get(name)},
                                 "values": {name: item.value for name, item in results.items()
                                            if item.value is not None and not item.issues},
                                 "usage": route_usage,
                                 "model": route_model,
                                 "cache_hit": route_cached})
            except Exception as error:
                if route == "vision":
                    record_vision_error(error)
                candidates = {}
                attempts.append({"page": page.number, "route": route,
                                 "seconds": time.perf_counter() - start,
                                 "features": page.features, "values": {},
                                 "auxiliary": auxiliary,
                                 "usage": route_usage,
                                 "error": str(error)[:500]})
            # Keep every candidate so disagreements remain visible.
            for name, values in candidates.items():
                merged[name].extend(values)
            scan_can_use_vision = (mode != "minimum_cost" and
                                   page.features.get("image_coverage", 0) >= .1)
            if not evidence_page.text.strip() and fixed != "vision" and not scan_can_use_vision and any(
                attempt.get("error") for attempt in attempts if attempt["page"] == page.number
            ):
                raise ExtractionFailure(f"No readable extraction for page {page.number}.", attempts, len(pages))
            evidence_pages.append(evidence_page)
        first_readable_page = next((page.text for page in evidence_pages if page.text.strip()), "")
        recognized_parts = document_identity_parts([first_readable_page]) if first_readable_page else []
        if recognized_parts:
            document_parts = recognized_parts
        merged = bind_candidates(merged, document_parts, selected_part, pages=evidence_pages,
                                 document_pages=evidence_pages)
        fields = validate_candidates(schema, merged, evidence_pages, prefer_supported=prefer_supported)
        winding_parts_by_page = {
            page.number: list(dict.fromkeys(
                cell["part"] for cell in page.table_cells.values()
                if cell.get("winding_selection") and cell.get("part")
            ))
            for page in evidence_pages
        }
        winding_parts = list(dict.fromkeys(
            part for parts in winding_parts_by_page.values() for part in parts
        ))
        winding_families = list(dict.fromkeys(
            part.rsplit(" winding ", 1)[0] for part in winding_parts
            if " winding " in part
        ))
        selected_winding = any(
            normalize_part(selected_part) == normalize_part(part) for part in winding_parts
        ) if selected_part else False
        if not fixed and mode != "minimum_cost":
            unresolved = {
                name for name, result in fields.items()
                if result.value is None and (
                    name in mandatory or any(
                        self._page_mentions_field(page, schema["properties"][name], name)
                        for page in evidence_pages
                    )
                )
            }
            page_names = {
                page.number: [name for name in unresolved
                              if self._page_mentions_field(page, schema["properties"][name], name)]
                for page in evidence_pages
            }
            has_labeled_page = any(page_names.values())
            scan_fallback_pages = {
                page.number for page in evidence_pages
                if not has_labeled_page and page.features.get("image_coverage", 0) >= .1
                and page.features.get("text_density", 0) < .5
            }
            possible_pages = [page for page in evidence_pages
                              if (page_names[page.number] or page.number in scan_fallback_pages)
                              and (not winding_parts_by_page.get(page.number) or selected_winding)]
            max_pages = min(
                VISION_POLICY[mode]["max_pages"],
                max(0, int(os.getenv("SCHEMATICAI_VISION_MAX_PAGES", "5"))),
            )
            possible_pages.sort(key=lambda page: (
                -len(page_names[page.number]), page.number
            ))
            for page in possible_pages[:max_pages]:
                requested_fields = (page_names[page.number] or sorted(unresolved)
                                    or list(schema["properties"]))
                field_names = [name for name in requested_fields
                               if name not in fields or fields[name].value is None]
                if not field_names:
                    continue
                reason = ", ".join(field_names)
                try:
                    if self.vision is None:
                        from datasheet_parser.engines.vision import OpenRouterVisionEngine
                        self.vision = OpenRouterVisionEngine()
                    reply = self.vision.extract(
                        page, schema, field_names, selected_part=selected_part,
                        cache_dir=cache_dir,
                        timeout_seconds=VISION_POLICY[mode]["timeout_seconds"],
                        remaining_budget_usd=max(0.0, paid_budget - vision_budget_spent),
                    )
                    candidates = {item.name: [item.candidate(page.number)] for item in reply.items}
                    if (len(document_parts) > 1 or winding_parts) and selected_part:
                        independent = bind_candidates(merged, document_parts, selected_part,
                                                      pages=evidence_pages,
                                                      document_pages=pages)
                        candidates = restrict_variant_vision_candidates(
                            candidates, independent, schema, selected_part)
                    candidates = bind_candidates(candidates, document_parts, selected_part,
                                                 pages=[page], document_pages=pages)
                    results = validate_candidates(schema, candidates, [page], prefer_supported=True)
                    for name, values in candidates.items():
                        merged.setdefault(name, []).extend(values)
                    for name, result in results.items():
                        if result.value is not None and not result.issues:
                            fields[name] = result
                        elif result.issues and name in fields:
                            fields[name].issues = list(dict.fromkeys(fields[name].issues + result.issues))
                    record_vision_reply(reply, results, page.number)
                    attempts.append({"page": page.number, "route": "vision",
                                     "reason": f"Unresolved fields after local validation: {reason}",
                                     "seconds": reply.seconds, "model": reply.model,
                                     "cache_hit": reply.cached, "usage": reply.usage,
                                     "values": {name: result.value for name, result in results.items()
                                                if result.value is not None and not result.issues},
                                     "validation_issues": {name: result.issues
                                                           for name, result in results.items()
                                                           if result.issues}})
                except Exception as error:
                    record_vision_error(error)
                    attempts.append({"page": page.number, "route": "vision",
                                     "reason": f"Unresolved fields after local validation: {reason}",
                                     "seconds": 0.0, "values": {},
                                     "error": f"{type(error).__name__}: {str(error)[:460]}"})
                    break
        requires_part_selection = bool(
            (not selected_part and (len(document_parts) > 1 or unbound_variant_fields or winding_parts))
            or (winding_parts and not selected_winding)
        )
        variant_selection_unverified = bool(
            selected_part and winding_parts and not selected_winding
        ) or bool(selected_part and any(
            name not in fields or fields[name].value is None for name in unbound_variant_fields
        ))
        if requires_part_selection:
            for result in fields.values():
                if result.value is not None:
                    result.value = None
                    result.raw = None
                    result.candidate_id = None
                if "Select a part to resolve multiple product variants." not in result.issues:
                    result.issues.append("Select a part to resolve multiple product variants.")
        requested_part_key = re.sub(r"[^a-z0-9]", "", selected_part or "", flags=re.I).lower()
        document_text_key = re.sub(r"[^a-z0-9]", "", " ".join(page.text for page in evidence_pages),
                                   flags=re.I).lower()
        requested_part_found = (not selected_part or requested_part_key in document_text_key or any(
            re.sub(r"[^a-z0-9]", "", part, flags=re.I).lower() ==
            requested_part_key for part in (*document_parts, *winding_families, *winding_parts)))
        return {"fields": {name: value.model_dump() for name, value in fields.items()},
                "timing": {"read_seconds": read_seconds},
                "attempts": attempts, "pages": source_page_count,
                "pages_processed": len(pages),
                "source_pages": source_page_count,
                "pages_truncated": source_page_count > len(pages),
                "routing": {"mode": mode, "vision_model": vision_model,
                            "vision_requests": vision_calls,
                            "vision_cache_hits": vision_cache_hits,
                            "vision_cost_usd": (vision_cost if vision_calls and vision_cost_reported
                                                else None),
                            "vision_suggestions": vision_suggestions},
                "requested_part": selected_part,
                "detected_parts": list(dict.fromkeys((*document_parts, *winding_families,
                                                       *winding_parts))),
                "requires_part_selection": requires_part_selection,
                "variant_selection_unverified": variant_selection_unverified,
                "requested_part_found": requested_part_found,
                "warnings": [{"page": a["page"], "route": a["route"], "error": a["error"]}
                             for a in attempts if a.get("error")]}

    @staticmethod
    def _page_mentions_field(page: Page, prop: dict, name: str) -> bool:
        text = page.text.lower()
        label = prop.get("description", name.replace("_", " "))
        labels = table_labels_for(label)
        if name in ("temperature_min", "temperature_max"):
            labels = (*labels, "Operating temperature", "Operational temperature",
                      "Operation temperature", "Working temperature")
        return any(item.lower() in text for item in labels)
