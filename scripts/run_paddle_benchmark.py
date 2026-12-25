"""Run only the forced PaddleOCR arm inside the worker image."""

import argparse
import hashlib
import importlib.metadata
import json
import time
from pathlib import Path

from datasheet_parser.benchmark import load_manifest, score_fields, validate_benchmark_dataset, write_csv
from datasheet_parser.pipeline import Pipeline
from datasheet_parser.specs import template


def package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "holdout"), default="holdout")
    parser.add_argument("--max-pages", type=int, default=10)
    parser.add_argument("--ids", help="Comma-separated document IDs to rerun.")
    parser.add_argument("--reuse-report", type=Path,
                        help="Full prior PaddleOCR report for unchanged documents.")
    args = parser.parse_args()
    if args.max_pages < 1:
        parser.error("--max-pages must be positive.")

    records = load_manifest(args.manifest)
    validate_benchmark_dataset(records)
    records = [record for record in records
               if not record["synthetic"] and record["split"] == args.split]
    record_by_id = {record["id"]: record for record in records}
    selected_ids = (set(filter(None, args.ids.split(","))) if args.ids is not None else
                    set(record_by_id))
    unknown_ids = selected_ids - set(record_by_id)
    if unknown_ids:
        parser.error(f"Unknown or filtered document IDs: {sorted(unknown_ids)}.")

    reusable = {}
    if args.reuse_report:
        if args.ids is None:
            parser.error("--reuse-report requires --ids so reused records are explicit.")
        previous = json.loads(args.reuse_report.read_text(encoding="utf-8"))
        if (previous.get("arm") != "paddleocr" or previous.get("split") != args.split
                or previous.get("page_limit") != args.max_pages):
            parser.error("The prior report must be PaddleOCR with the same split and page limit.")
        reusable = {run["document_id"]: run for run in previous.get("runs", [])}
        expected = {record["id"]: (record["category"], record["document_sha256"])
                    for record in records}
        observed = {key: (run.get("category"), run.get("sha256"))
                    for key, run in reusable.items()}
        if observed != expected or len(reusable) != len(records):
            parser.error("The prior PaddleOCR report must cover the same documents and hashes.")

    pipeline = Pipeline()
    runs = []
    for record in records:
        if record["id"] not in selected_ids:
            runs.append(reusable[record["id"]])
            continue
        started = time.perf_counter()
        try:
            result = pipeline.run(
                Path(record["resolved_path"]), template(record["category"]),
                fixed="paddle", selected_part=record.get("selected_part"),
                max_pages=args.max_pages,
                cache_dir=Path("/run-budget/paddle-cache") / record["id"],
            )
            counts = score_fields(template(record["category"]), record["ground_truth"],
                                  result["fields"])
            runs.append({
                "document_id": record["id"], "category": record["category"],
                "synthetic": False, "split": record["split"], "sha256": record["document_sha256"],
                "arm": "paddleocr", "seconds": time.perf_counter() - started, **counts,
                "vision_requests": 0, "vision_cache_hits": 0, "vision_cost_usd": 0.0,
                "vision_model": None, "source_pages": result.get("source_pages"),
                "pages_processed": result.get("pages_processed"),
                "pages_truncated": result.get("pages_truncated", False),
                "failed": False, "partial": bool(result.get("warnings")),
                "warning_count": len(result.get("warnings", [])),
                "error": "; ".join(warning.get("error", "")
                                     for warning in result.get("warnings", [])) or None,
            })
        except Exception as error:
            runs.append({
                "document_id": record["id"], "category": record["category"],
                "synthetic": False, "split": record["split"], "sha256": record["document_sha256"],
                "arm": "paddleocr", "seconds": time.perf_counter() - started,
                **score_fields(template(record["category"]), record["ground_truth"], {}),
                "vision_requests": 0, "vision_cache_hits": 0, "vision_cost_usd": 0.0,
                "vision_model": None, "source_pages": None, "pages_processed": None,
                "pages_truncated": False, "failed": True, "partial": False,
                "warning_count": 0, "error": str(error)[:500],
            })

    report = {
        "arm": "paddleocr", "split": args.split,
        "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "page_limit": args.max_pages,
        "runtime": {"paddleocr": package_version("paddleocr"),
                    "paddlepaddle": package_version("paddlepaddle")},
        "document_count": len(records), "runs": runs,
        "rerun_document_ids": sorted(selected_ids),
        "reused_document_count": len(records) - len(selected_ids),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    write_csv(args.output.with_suffix(".csv"), runs)
    print(json.dumps({"report": str(args.output), "document_count": len(records),
                      "rerun_document_ids": sorted(selected_ids),
                      "reused_document_count": len(records) - len(selected_ids),
                      "runtime": report["runtime"],
                      "failed_runs": sum(run["failed"] for run in runs)}, indent=2))


if __name__ == "__main__":
    main()
