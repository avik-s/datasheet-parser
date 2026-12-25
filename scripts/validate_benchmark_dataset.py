"""Verify the manifest before predictions or paid model calls."""

import argparse
import hashlib
import json
from pathlib import Path

from datasheet_parser.benchmark import load_manifest, validate_benchmark_dataset


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=ROOT / "benchmarks/manifest.jsonl")
    args = parser.parse_args()
    manifest_path = args.manifest.resolve()
    records = load_manifest(manifest_path)
    summary = validate_benchmark_dataset(records)
    summary["manifest_sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    summary["synthetic_smoke_records"] = sum(record["synthetic"] for record in records)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
