"""Page routing, extraction and bounded validation fallback."""

import re
import time
from pathlib import Path

from datasheet_parser.engines.extractors import DoclingEngine, OCREngine, text_extract
from datasheet_parser.engines.pages import read_pages
from datasheet_parser.part_binding import bind_candidates, document_identity_parts
from datasheet_parser.specs import Page, labels_for, validate_candidates

ROUTES = ("text", "layout", "ocr")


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


class Pipeline:
    def __init__(self):
        self.ocr = OCREngine()
        self.layout = DoclingEngine()

    def run(self, path: Path, schema: dict, fixed: str | None = None,
            selected_part: str | None = None) -> dict:
        if fixed is not None and fixed not in ROUTES:
            raise ValueError("Unknown route.")
        started = time.perf_counter()
        # Both policies see the same native word geometry and render on demand.
        pages = read_pages(path, lazy_images=True)
        document_parts = document_identity_parts([page.text for page in pages])
        read_seconds = time.perf_counter() - started
        merged = {name: [] for name in schema["properties"]}
        evidence_pages = []
        attempts = []
        prefer_supported = not fixed
        mandatory = set(schema.get("required", []))
        mandatory.update(name for name, prop in schema["properties"].items() if prop.get("x-required"))
        for page in pages:
            corrupted = likely_corrupted_text(page.primary_text or page.text)
            page.features["corrupted_text"] = corrupted
            route = fixed or ("ocr" if corrupted else deterministic_route(page.features))
            native_policy = not fixed
            if native_policy and route == "layout":
                route = "text"
            routes = [route] if fixed else list(dict.fromkeys([route, "text", "layout", "ocr"]))
            if prefer_supported and route != "ocr":
                routes = list(dict.fromkeys([route, "layout", "ocr"]))
            if native_policy:
                # Searchable pages already have word coordinates for table extraction.
                # OCR is reserved for pages without trustworthy text.
                routes = [route]
            evidence_page = page
            selected = {}
            collected = {}
            ocr_result = None
            auxiliary = []

            def read_ocr(hidden=False):
                nonlocal ocr_result
                if ocr_result is None:
                    started = time.perf_counter()
                    try:
                        ocr_result = self.ocr.extract(page, schema)
                    finally:
                        if hidden:
                            auxiliary.append({"route": "ocr", "seconds": time.perf_counter() - started})
                return ocr_result

            for engine in routes:
                start = time.perf_counter()
                auxiliary = []
                try:
                    if engine == "text":
                        candidates = text_extract(evidence_page, schema)
                    elif engine == "layout":
                        candidates, extracted = self.layout.extract(path, page, schema)
                        cells = {**evidence_page.table_cells, **extracted.table_cells}
                        evidence_page = Page(page.number, evidence_page.text + "\n" + extracted.text,
                                             b"", page.width, page.height, page.features)
                        evidence_page.table_cells = cells
                    elif engine == "ocr":
                        candidates, extracted = read_ocr()
                        cells = evidence_page.table_cells
                        evidence_page = Page(page.number, evidence_page.text + "\n" + extracted.text,
                                             b"", page.width, page.height, page.features)
                        evidence_page.table_cells = cells
                    else:
                        raise ValueError("Unknown route.")
                    candidates = {
                        name: [candidate for candidate in values
                               if candidate.source and candidate.source.page == page.number]
                        for name, values in candidates.items() if name in schema["properties"]
                    }
                    candidates = bind_candidates(candidates, document_parts, selected_part,
                                                 pages=[evidence_page])
                    results = validate_candidates(schema, candidates, [evidence_page],
                                                  prefer_supported=prefer_supported)
                    accepted = {name: candidates[name] for name, result in results.items()
                                if result.value is not None and not result.issues}
                    for name, values in accepted.items():
                        selected.setdefault(name, values)
                    for name, values in candidates.items():
                        if values:
                            collected.setdefault(name, []).extend(values)
                    attempts.append({"page": page.number, "route": engine,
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
                                     "usage": {}})
                except Exception as error:
                    attempts.append({"page": page.number, "route": engine,
                                     "seconds": time.perf_counter() - start,
                                     "features": page.features, "values": {},
                                     "auxiliary": auxiliary,
                                     "error": str(error)[:500]})
                if fixed or len(selected) == len(schema["properties"]):
                    break
                # Optional fields may be absent. Escalate only when expected fields are missing.
                expected = set(schema.get("required", []))
                expected.update(name for name, prop in schema["properties"].items()
                                if prop.get("x-required") or
                                any(label.lower() in evidence_page.text.lower() for label in
                                    labels_for(prop.get("description", name.replace("_", " ")))))
                if re.search(r"\b(?:operating|operational)\s+temperature\b", evidence_page.text, re.IGNORECASE):
                    expected.update({"temperature_min", "temperature_max"} & schema["properties"].keys())
                if expected and expected <= selected.keys():
                    break
                if not expected and selected:
                    break
                if (not expected and engine == "layout" and page.features["text_density"] > .5
                        and page.features["image_coverage"] < .4):
                    break
                if (prefer_supported and engine == "layout" and not selected
                        and page.features["image_coverage"] >= .4 and not mandatory
                        and re.search(r"\boperat(?:ing|ional)\s+temperature[^\n]{0,80}\d",
                                      evidence_page.text, re.IGNORECASE)):
                    routes.extend(route for route in ("ocr",) if route not in routes)
            # Retain all candidates across routes so disagreements remain visible.
            for name, values in collected.items():
                merged[name].extend(values)
            if not evidence_page.text.strip() and any(
                attempt.get("error") for attempt in attempts if attempt["page"] == page.number
            ):
                raise ExtractionFailure(f"No readable extraction for page {page.number}.", attempts, len(pages))
            evidence_pages.append(evidence_page)
        fields = validate_candidates(schema, merged, evidence_pages, prefer_supported=prefer_supported)
        requires_part_selection = not selected_part and len(document_parts) > 1
        if requires_part_selection:
            for result in fields.values():
                if result.value is not None:
                    result.value = None
                    result.raw = None
                    result.candidate_id = None
                if "Select a part to resolve multiple product variants." not in result.issues:
                    result.issues.append("Select a part to resolve multiple product variants.")
        requested_part_key = re.sub(r"[^a-z0-9]", "", selected_part or "", flags=re.I).lower()
        document_text_key = re.sub(r"[^a-z0-9]", "", " ".join(page.text for page in pages),
                                   flags=re.I).lower()
        requested_part_found = (not selected_part or requested_part_key in document_text_key or any(
            re.sub(r"[^a-z0-9]", "", part, flags=re.I).lower() ==
            requested_part_key
            for part in document_parts))
        return {"fields": {name: value.model_dump() for name, value in fields.items()},
                "timing": {"read_seconds": read_seconds},
                "attempts": attempts, "pages": len(pages),
                "requested_part": selected_part,
                "detected_parts": document_parts,
                "requires_part_selection": requires_part_selection,
                "requested_part_found": requested_part_found,
                "warnings": [{"page": a["page"], "route": a["route"], "error": a["error"]}
                             for a in attempts if a.get("error")]}
