"""Merge the worker-only PaddleOCR arm into the paired holdout report."""

import argparse
import json
from pathlib import Path

from datasheet_parser.benchmark import aggregate_runs, write_csv


ARMS = ("local", "pymupdf", "paddleocr", "always_vision", "adaptive_balanced",
        "v0_1_baseline")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("paddle", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    base = json.loads(args.base.read_text(encoding="utf-8"))
    paddle = json.loads(args.paddle.read_text(encoding="utf-8"))
    if base.get("split") != paddle.get("split") or base.get("page_limit") != paddle.get("page_limit"):
        parser.error("Base and PaddleOCR runs must use the same split and page limit.")
    if base.get("manifest_sha256") != paddle.get("manifest_sha256"):
        parser.error("Base and PaddleOCR runs must use the same frozen manifest.")
    if paddle.get("arm") != "paddleocr":
        parser.error("The second report is not the forced PaddleOCR arm.")

    existing_paddle = [run for run in base["runs"] if run["arm"] == "paddleocr"]
    if existing_paddle:
        parser.error("The base report already contains a PaddleOCR arm.")
    base_docs = {run["document_id"]: (run["category"], run["sha256"])
                 for run in base["runs"]}
    paddle_docs = {run["document_id"]: (run["category"], run["sha256"])
                   for run in paddle["runs"]}
    if base_docs != paddle_docs or len(paddle_docs) != paddle["document_count"]:
        parser.error("PaddleOCR must cover the exact same holdout documents and hashes.")

    runs = base["runs"] + paddle["runs"]
    for arm in ARMS:
        if sum(run["arm"] == arm for run in runs) != len(base_docs):
            parser.error(f"Arm {arm} must have one run per holdout document.")
    base["runs"] = runs
    base["arm_count"] = len(ARMS)
    base["by_arm"] = {arm: aggregate_runs([run for run in runs if run["arm"] == arm])
                      for arm in ARMS}
    categories = sorted({run["category"] for run in runs})
    splits = sorted({run["split"] for run in runs})
    base["by_category"] = {
        category: {arm: aggregate_runs([run for run in runs
                                        if run["category"] == category and run["arm"] == arm])
                   for arm in ARMS}
        for category in categories
    }
    base["by_split"] = {
        split: {arm: aggregate_runs([run for run in runs
                                     if run["split"] == split and run["arm"] == arm])
                for arm in ARMS}
        for split in splits
    }
    base["paddle_runtime"] = paddle.get("runtime")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(base, indent=2) + "\n", encoding="utf-8")
    write_csv(args.output.with_suffix(".csv"), runs)
    print(json.dumps({"report": str(args.output), "documents": base["document_count"],
                      "arms": base["arm_count"], "paddle_runtime": base["paddle_runtime"]}, indent=2))


if __name__ == "__main__":
    main()
