"""Run a paired extraction benchmark from a JSON Lines ground-truth manifest."""

import csv
import hashlib
import io
import json
import math
import os
import platform
import re
import subprocess
import tarfile
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter

from datasheet_parser.pipeline import Pipeline
from datasheet_parser.engines.vision import OPENROUTER_URL, PROMPT_VERSION
from datasheet_parser.part_binding import normalize_part
from datasheet_parser.specs import normalize, template


ARMS = (
    ("local", None, "minimum_cost"),
    ("pymupdf", "text", "minimum_cost"),
    ("paddleocr", "paddle", "minimum_cost"),
    ("always_vision", "vision", "minimum_cost"),
    ("adaptive_balanced", None, "balanced"),
)
SCORER_VERSION = "verified-evidence-v2"


def load_manifest(path: Path) -> list[dict]:
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid manifest JSON on line {line_number}.") from error
        required = {"id", "category", "path", "synthetic", "ground_truth"}
        if not required <= record.keys():
            raise ValueError(f"Manifest line {line_number} is missing required keys.")
        if not isinstance(record["synthetic"], bool) or not isinstance(record["ground_truth"], dict):
            raise ValueError(f"Manifest line {line_number} has invalid ground-truth metadata.")
        document = (path.parent / record["path"]).resolve()
        if not document.is_file():
            raise ValueError(f"Manifest document does not exist on line {line_number}.")
        document_sha256 = hashlib.sha256(document.read_bytes()).hexdigest()
        if record.get("sha256") and record["sha256"].lower() != document_sha256:
            raise ValueError(f"Manifest document hash does not match on line {line_number}.")
        record["resolved_path"] = str(document)
        record["document_sha256"] = document_sha256
        records.append(record)
    if not records:
        raise ValueError("The benchmark manifest has no documents.")
    return records


def validate_benchmark_dataset(records: list[dict]) -> dict:
    """Validate frozen real-data labels, source evidence, and split isolation."""
    real = [record for record in records if not record["synthetic"]]
    expected_per_category = {"motor": {"development": 4, "holdout": 6},
                             "actuator": {"development": 4, "holdout": 6},
                             "sensor": {"development": 4, "holdout": 6}}
    if len(real) != 30:
        raise ValueError(f"needs 30 real datasheets; found {len(real)}.")
    ids = [record["id"] for record in real]
    hashes = [record["document_sha256"] for record in real]
    if len(set(ids)) != len(ids):
        raise ValueError("Real datasheet IDs must be unique.")
    if len(set(hashes)) != len(hashes):
        raise ValueError("Real datasheet source hashes must be unique.")
    counts = {category: {split: sum(record["category"] == category and record.get("split") == split
                                   for record in real)
                         for split in ("development", "holdout")}
              for category in expected_per_category}
    if counts != expected_per_category:
        raise ValueError(f"Expected 4 development and 6 holdout documents per category; got {counts}.")

    for record in real:
        missing_source = [name for name in ("publisher", "family", "source_url", "source_revision")
                          if not record.get(name)]
        if missing_source or not re.fullmatch(r"[0-9a-f]{64}", record.get("sha256", "")):
            raise ValueError(f"{record['id']} is missing source identity, revision, or SHA-256 metadata.")
        if not record["source_url"].startswith("https://"):
            raise ValueError(f"{record['id']} must use an HTTPS source URL.")
        labels = record["ground_truth"]
        if not 4 <= len(labels) <= 6:
            raise ValueError(f"{record['id']} must label 4–6 target fields.")
        document = Path(record["resolved_path"])
        try:
            import pymupdf
        except ImportError as error:
            raise RuntimeError("Install project dependencies to verify source page citations.") from error
        with pymupdf.open(document) as pdf:
            for name, label in labels.items():
                if not isinstance(label, dict) or "value" not in label:
                    raise ValueError(f"{record['id']}:{name} needs an explicit value or null label.")
                if label["value"] is None:
                    if not label.get("absent_reason"):
                        raise ValueError(f"{record['id']}:{name} needs an explicit absent reason.")
                    continue
                if not all(label.get(key) for key in ("unit", "page", "quote", "part")):
                    raise ValueError(f"{record['id']}:{name} needs unit, page, quote, and part evidence.")
                page_number = label["page"]
                if not isinstance(page_number, int) or not 1 <= page_number <= len(pdf):
                    raise ValueError(f"{record['id']}:{name} points outside the source PDF.")
                page_text = _citation_text(pdf[page_number - 1].get_text())
                quote = _citation_text(label["quote"])
                if not quote or quote not in page_text:
                    raise ValueError(f"{record['id']}:{name} quote is not present on page {page_number}.")

    for key in ("publisher", "family"):
        splits: dict[str, set[str]] = {}
        for record in real:
            splits.setdefault(record[key].casefold(), set()).add(record["split"])
        leaked = sorted(value for value, group_splits in splits.items() if len(group_splits) > 1)
        if leaked:
            raise ValueError(f"The {key} split leaks across development and holdout: {leaked[0]}.")
    return {"real_documents": len(real), "by_category": counts,
            "development_documents": sum(record["split"] == "development" for record in real),
            "holdout_documents": sum(record["split"] == "holdout" for record in real),
            "label_count": sum(len(record["ground_truth"]) for record in real)}


def _citation_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = normalized.translate(str.maketrans({"−": "-", "–": "-", "—": "-", "‒": "-", "‑": "-"}))
    return " ".join(normalized.split())


def run_benchmark(manifest_path: Path, output_path: Path, *, include_vision: bool = True,
                  include_paddle: bool = True,
                  split: str | None = None, page_limit: int = 10,
                  document_ids: set[str] | None = None,
                  baseline_commit: str = "37a1cc34b8a207d681f7be9542d17ce3cafc8c00") -> dict:
    if page_limit < 1:
        raise ValueError("Page limit must be positive.")
    records = load_manifest(manifest_path)
    validate_benchmark_dataset(records)
    if split:
        if split not in {"development", "holdout"}:
            raise ValueError("Benchmark split must be development or holdout.")
        records = [record for record in records
                   if not record["synthetic"] and record["split"] == split]
    if document_ids is not None:
        records = [record for record in records if record["id"] in document_ids]
        found = {record["id"] for record in records}
        if found != document_ids:
            raise ValueError(f"Unknown or filtered document IDs: {sorted(document_ids - found)}.")
    if not records:
        raise ValueError("No documents match the requested benchmark selection.")
    arms = tuple(arm for arm in ARMS
                 if (include_vision or arm[0] not in {"always_vision", "adaptive_balanced"})
                 and (include_paddle or arm[0] != "paddleocr"))
    arm_names = [arm[0] for arm in arms] + ["v0_1_baseline"]
    runs = []
    with tempfile.TemporaryDirectory(prefix="datasheet-parser-v01-") as temp_dir:
        baseline_root = _unpack_baseline(manifest_path.parent.parent, baseline_commit,
                                         Path(temp_dir) / "baseline")
        for record in records:
            schema = template(record["category"])
            selected_part = record.get("selected_part")
            expected = record["ground_truth"]
            base = {"document_id": record["id"], "category": record["category"],
                    "synthetic": bool(record["synthetic"]),
                    "split": record.get("split", "unspecified"),
                    "sha256": record["document_sha256"]}
            for arm_name, fixed, mode in arms:
                started = time.perf_counter()
                try:
                    result = Pipeline().run(
                        Path(record["resolved_path"]), schema, fixed=fixed,
                        selected_part=selected_part, mode=mode, max_pages=page_limit,
                        cache_dir=output_path.parent / ("." + output_path.stem + "_cache") /
                        record["id"] / arm_name,
                    )
                    counts = score_fields(schema, expected, result["fields"])
                    routing = result.get("routing", {})
                    warning_text = "; ".join(
                        f"page {warning.get('page')} {warning.get('route')}: {warning.get('error')}"
                        for warning in result.get("warnings", [])
                    ) or None
                    runs.append({**base, "arm": arm_name,
                                 "seconds": time.perf_counter() - started, **counts,
                                 "attempts": _attempt_summary(result.get("attempts", [])),
                                 "vision_requests": routing.get("vision_requests", 0),
                                 "vision_cache_hits": routing.get("vision_cache_hits", 0),
                                 "vision_cost_usd": routing.get("vision_cost_usd"),
                                 "vision_model": routing.get("vision_model"),
                                 "source_pages": result.get("source_pages"),
                                 "pages_processed": result.get("pages_processed", result.get("pages")),
                                 "pages_truncated": result.get("pages_truncated", False),
                                 "failed": False, "partial": bool(warning_text),
                                 "warning_count": len(result.get("warnings", [])),
                                 "error": warning_text})
                except Exception as error:
                    runs.append({**base, "arm": arm_name,
                                 "seconds": time.perf_counter() - started,
                                 **score_fields(schema, expected, {}),
                                 "attempts": [],
                                 "vision_requests": 0, "vision_cache_hits": 0,
                                 "vision_cost_usd": None, "vision_model": None,
                                 "source_pages": None, "pages_processed": None,
                                 "pages_truncated": False,
                                 "failed": True, "partial": False, "warning_count": 0,
                                 "error": str(error)[:500]})

            started = time.perf_counter()
            try:
                baseline_pdf = _baseline_document(
                    Path(temp_dir) / "documents" / f"{record['id']}.pdf",
                    Path(record["resolved_path"]), page_limit,
                )
                predictions = _run_baseline(baseline_root, baseline_pdf,
                                            record["category"], selected_part)
                runs.append({**base, "arm": "v0_1_baseline",
                             "seconds": time.perf_counter() - started,
                             **score_fields(schema, expected, predictions),
                             "attempts": [],
                             "vision_requests": 0, "vision_cache_hits": 0,
                             "vision_cost_usd": 0.0, "vision_model": None,
                             "failed": False, "partial": False, "warning_count": 0,
                             "error": None})
            except Exception as error:
                runs.append({**base, "arm": "v0_1_baseline",
                             "seconds": time.perf_counter() - started,
                             **score_fields(schema, expected, {}),
                             "attempts": [],
                             "vision_requests": 0, "vision_cache_hits": 0,
                             "vision_cost_usd": 0.0, "vision_model": None,
                             "failed": True, "partial": False, "warning_count": 0,
                             "error": str(error)[:500]})

    report = {
        "scorer_version": SCORER_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "manifest": str(manifest_path.resolve().relative_to(
            manifest_path.parent.parent.resolve())),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "commit": git_commit(manifest_path.parent),
        "working_tree_dirty": git_is_dirty(manifest_path.parent),
        "document_count": len(records),
        "synthetic_document_count": sum(bool(item["synthetic"]) for item in records),
        "split": split or "all",
        "page_limit": page_limit,
        "baseline_commit": baseline_commit,
        "python_version": platform.python_version(),
        "pymupdf_version": getattr(__import__("pymupdf"), "VersionBind", None),
        "vision_model_requested": os.getenv("SCHEMATICAI_VISION_MODEL") if include_vision else None,
        "vision_endpoint": os.getenv("SCHEMATICAI_OPENROUTER_URL", OPENROUTER_URL)
        if include_vision else None,
        "vision_prompt_version": PROMPT_VERSION,
        "vision_max_pages": int(os.getenv("SCHEMATICAI_VISION_MAX_PAGES", "5")) if include_vision else 0,
        "vision_max_cost_per_document_usd": float(
            os.getenv("SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD", "0")) if include_vision else 0,
        "arm_count": len(arm_names),
        "by_arm": {arm_name: aggregate_runs([run for run in runs if run["arm"] == arm_name])
                   for arm_name in arm_names},
        "by_category": {
            category: {arm_name: aggregate_runs([run for run in runs
                                                  if run["category"] == category and
                                                  run["arm"] == arm_name])
                       for arm_name in arm_names}
            for category in sorted({item["category"] for item in records})
        },
        "by_split": {
            split_name: {arm_name: aggregate_runs([run for run in runs
                                                    if run["split"] == split_name and
                                                    run["arm"] == arm_name])
                         for arm_name in arm_names}
            for split_name in sorted({item.get("split", "unspecified") for item in records})
        },
        "runs": runs,
    }
    if os.getenv("SCHEMATICAI_RUN_BUDGET_PATH"):
        from datasheet_parser.budget import configured_ledger
        report["provider_budget"] = configured_ledger().summary()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    write_csv(output_path.with_suffix(".csv"), runs)
    return report


def _unpack_baseline(repository: Path, commit: str, destination: Path) -> Path:
    archive = subprocess.check_output(["git", "archive", commit], cwd=repository)
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
        bundle.extractall(destination, filter="data")
    return destination


def _baseline_document(destination: Path, source: Path, page_limit: int) -> Path:
    import pymupdf

    destination.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(source) as document, pymupdf.open() as excerpt:
        excerpt.insert_pdf(document, from_page=0, to_page=min(page_limit, len(document)) - 1)
        excerpt.save(destination, garbage=4, deflate=True)
    return destination


def _run_baseline(baseline_root: Path, document: Path, category: str,
                  selected_part: str | None) -> dict:
    script = (
        "import json,sys; from pathlib import Path; "
        "from datasheet_parser.pipeline import Pipeline; "
        "from datasheet_parser.specs import template; "
        "result=Pipeline().run(Path(sys.argv[1]), template(sys.argv[2]), "
        "selected_part=(sys.argv[3] or None)); print(json.dumps(result['fields']))"
    )
    environment = {**os.environ, "PYTHONPATH": str(baseline_root)}
    completed = subprocess.run([os.sys.executable, "-c", script, str(document), category,
                                selected_part or ""], cwd=baseline_root, env=environment,
                               text=True, capture_output=True, check=True, timeout=900)
    return json.loads(completed.stdout.splitlines()[-1])


def score_fields(schema: dict, expected: dict, predictions: dict) -> dict:
    true_positive = false_positive = false_negative = 0
    numeric_true_positive = 0
    present_fields = 0
    cited = 0
    accepted = 0
    absent_fields = 0
    correctly_abstained = 0
    abstained_present = 0
    false_fills = 0
    wrong_part_accepts = 0
    missing_part_accepts = 0
    unverified_accepts = 0
    unscored_fields = 0
    details = {}
    unknown = set(expected) - set(schema["properties"])
    if unknown:
        raise ValueError(f"Ground truth includes an unknown field {sorted(unknown)[0]}.")
    for name in schema["properties"]:
        if name not in expected:
            unscored_fields += 1
            continue
        truth = expected[name]
        predicted = predictions.get(name) or {}
        actual_value = predicted.get("value")
        truth_value = truth.get("value") if truth else None
        value_matches = False
        citation_matches = False
        wrong_part = False
        missing_part = False
        source = (predicted.get("raw") or {}).get("source") or {}
        if truth_value is not None and actual_value is not None:
            prop = schema["properties"][name]
            target = prop.get("x-unit")
            truth_unit = truth.get("unit")
            normalized_truth = normalize(truth_value, truth_unit, target)
            value_matches = _same_value(actual_value, normalized_truth)
            present_fields += 1
            numeric_true_positive += int(value_matches)
        elif truth_value is not None:
            present_fields += 1
            abstained_present += 1
            false_negative += 1
        else:
            absent_fields += 1
            if actual_value is not None:
                false_positive += 1
                false_fills += 1
            else:
                correctly_abstained += 1

        if actual_value is not None:
            accepted += 1
            expected_page = truth.get("page") if truth else None
            expected_quote = " ".join((truth.get("quote") or "").casefold().split()) if truth else ""
            actual_quote = " ".join((source.get("quote") or "").casefold().split())
            expected_part = truth.get("part") if truth else None
            expected_cell = truth.get("table_cell") if truth else None
            actual_part = source.get("part")
            wrong_part = bool(expected_part and actual_part and
                              normalize_part(actual_part) != normalize_part(expected_part))
            missing_part = bool(expected_part and not actual_part)
            wrong_part_accepts += int(wrong_part)
            missing_part_accepts += int(missing_part)
            quote_matches = _quote_supported(expected_quote, actual_quote,
                                             source.get("context") or "")
            citation_matches = bool(source and expected_page is not None
                                    and source.get("page") == expected_page and quote_matches
                                    and not wrong_part and not missing_part
                                    and (expected_cell is None or source.get("table_cell") == expected_cell))
            cited += int(citation_matches)
            if truth_value is not None:
                if value_matches and citation_matches:
                    true_positive += 1
                else:
                    false_positive += 1
                    false_negative += 1
                    unverified_accepts += 1
            elif actual_value is not None:
                unverified_accepts += 1
        details[name] = {
            "truth": truth_value,
            "prediction": actual_value,
            "value_correct": value_matches,
            "verified_correct": bool(value_matches and citation_matches),
            "accepted": actual_value is not None,
            "citation_correct": citation_matches,
            "wrong_part": wrong_part,
            "scored": True,
        }

    precision_denominator = true_positive + false_positive
    recall_denominator = true_positive + false_negative
    precision = true_positive / precision_denominator if precision_denominator else None
    recall = true_positive / recall_denominator if recall_denominator else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision is not None and recall is not None and precision + recall else 0.0
          if precision is not None and recall is not None else None)
    return {
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "field_precision": precision,
        "field_recall": recall,
        "field_f1": f1,
        "numeric_true_positive": numeric_true_positive,
        "numeric_accuracy": numeric_true_positive / present_fields if present_fields else None,
        "numeric_precision": (numeric_true_positive / max(0, accepted - false_fills)
                              if accepted > false_fills else None),
        "numeric_recall": numeric_true_positive / present_fields if present_fields else None,
        "citation_accuracy": cited / accepted if accepted else None,
        "cited_fields": cited,
        "accepted_fields": accepted,
        "present_fields": present_fields,
        "absent_fields": absent_fields,
        "correctly_abstained": correctly_abstained,
        "abstained_present": abstained_present,
        "false_fills": false_fills,
        "wrong_part_accepts": wrong_part_accepts,
        "missing_part_accepts": missing_part_accepts,
        "unverified_accepts": unverified_accepts,
        "unscored_fields": unscored_fields,
        "field_details": details,
    }


def _quote_supported(expected_quote: str, actual_quote: str, context: str = "") -> bool:
    """Require the annotated words and numbers to appear in the cited cell/row."""
    if not expected_quote:
        return False
    expected = _citation_tokens(expected_quote)
    actual = _citation_tokens(" ".join(item for item in (actual_quote, context) if item))
    return bool(expected and not (expected - actual))


def _citation_tokens(text: str) -> Counter:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    normalized = normalized.translate(str.maketrans({"−": "-", "–": "-", "‒": "-", "‑": "-"}))
    tokens = re.findall(r"[a-zµ]+|[-+]?\d[\d,.'’]*", normalized)
    output = []
    for token in tokens:
        if token[0].isdigit() or token[0] in "-+":
            # Treat comma groups such as 1,000 and 1 000 as the same printed number.
            numeric = token.replace("'", "’")
            if re.fullmatch(r"\d{1,3}(?:,\d{3})+", numeric):
                numeric = numeric.replace(",", "")
            output.append(numeric)
        else:
            output.append(token)
    return Counter(output)


def aggregate_runs(runs: list[dict]) -> dict:
    if not runs:
        return {"run_count": 0}
    tp = sum(run["true_positive"] for run in runs)
    numeric_tp = sum(run.get("numeric_true_positive", run["true_positive"]) for run in runs)
    fp = sum(run["false_positive"] for run in runs)
    fn = sum(run["false_negative"] for run in runs)
    accepted = sum(run["accepted_fields"] for run in runs)
    present = sum(run["present_fields"] for run in runs)
    false_fills = sum(run.get("false_fills", 0) for run in runs)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision is not None and recall is not None and precision + recall else None
    cited = sum(run["cited_fields"] for run in runs)
    times = [run["seconds"] for run in runs]
    cost_values = [run["vision_cost_usd"] for run in runs if run["vision_cost_usd"] is not None]
    return {
        "run_count": len(runs),
        "true_positive": tp,
        "false_positive": fp,
        "false_negative": fn,
        "field_precision": precision,
        "field_recall": recall,
        "field_f1": f1,
        "numeric_true_positive": numeric_tp,
        "numeric_accuracy": numeric_tp / present if present else None,
        "numeric_precision": numeric_tp / (accepted - false_fills)
        if accepted > false_fills else None,
        "numeric_recall": numeric_tp / present if present else None,
        "citation_accuracy": cited / accepted if accepted else None,
        "cited_fields": cited,
        "accepted_fields": accepted,
        "present_fields": present,
        "absent_fields": sum(run.get("absent_fields", 0) for run in runs),
        "correctly_abstained": sum(run.get("correctly_abstained", 0) for run in runs),
        "abstained_present": sum(run.get("abstained_present", 0) for run in runs),
        "false_fills": false_fills,
        "wrong_part_accepts": sum(run.get("wrong_part_accepts", 0) for run in runs),
        "missing_part_accepts": sum(run.get("missing_part_accepts", 0) for run in runs),
        "unverified_accepts": sum(run.get("unverified_accepts", 0) for run in runs),
        "unscored_fields": sum(run.get("unscored_fields", 0) for run in runs),
        "vision_requests": sum(run["vision_requests"] for run in runs),
        "vision_cache_hits": sum(run.get("vision_cache_hits", 0) for run in runs),
        "vision_attempts": sum(run["vision_requests"] + run.get("vision_cache_hits", 0)
                                for run in runs),
        "live_vision_cost_usd": sum(cost_values),
        "mean_vision_cost_usd": sum(cost_values) / len(cost_values) if cost_values else None,
        "provider_cost_observations": len(cost_values),
        "p50_seconds": percentile(times, 50),
        "p95_seconds": percentile(times, 95),
        "failed_runs": sum(bool(run["failed"]) for run in runs),
        "partial_runs": sum(bool(run.get("partial")) for run in runs),
    }


def percentile(values: list[float], percentile_value: int) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * percentile_value / 100) - 1)
    return ordered[index]


def _attempt_summary(attempts: list[dict]) -> list[dict]:
    """Persist routing diagnostics without provider payloads or source quotations."""
    summary = []
    for attempt in attempts:
        item = {key: attempt[key] for key in
                ("page", "route", "seconds", "reason", "model", "cache_hit", "error")
                if key in attempt}
        usage = attempt.get("usage") or {}
        if usage:
            item["usage"] = {key: usage[key] for key in
                             ("input_tokens", "output_tokens", "cost_usd", "provider")
                             if key in usage}
        summary.append(item)
    return summary


def _same_value(actual: float | str, expected: float | str) -> bool:
    if isinstance(actual, (float, int)) and isinstance(expected, (float, int)):
        return math.isclose(float(actual), float(expected), rel_tol=1e-6, abs_tol=1e-6)
    return str(actual).strip().casefold() == str(expected).strip().casefold()


def git_commit(directory: Path) -> str | None:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=directory,
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def git_is_dirty(directory: Path) -> bool | None:
    try:
        status = subprocess.check_output(["git", "status", "--porcelain"], cwd=directory,
                                         text=True, stderr=subprocess.DEVNULL)
        return bool(status.strip())
    except (OSError, subprocess.CalledProcessError):
        return None


def write_csv(path: Path, runs: list[dict]) -> None:
    columns = ["document_id", "category", "synthetic", "split", "arm", "seconds",
               "field_precision", "field_recall", "field_f1", "numeric_accuracy",
               "numeric_precision", "numeric_recall", "citation_accuracy", "vision_requests", "vision_cache_hits",
               "vision_cost_usd", "vision_model", "failed", "partial", "warning_count",
               "false_fills", "abstained_present", "wrong_part_accepts", "missing_part_accepts",
               "unverified_accepts", "unscored_fields",
               "source_pages", "pages_processed", "pages_truncated", "error"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(runs)
