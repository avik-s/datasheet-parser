"""Command line entry point for datasheet extraction."""

import argparse
import json
import os
from pathlib import Path

from datasheet_parser.benchmark import run_benchmark
from datasheet_parser.pipeline import EXECUTION_MODES, FIXED_ROUTES, Pipeline
from datasheet_parser.specs import template


def _load_local_env(env_path: Path | None = None) -> None:
    """Load ignored local credentials for CLI runs without echoing their values."""
    env_path = env_path or Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        name = name.removeprefix("export ").strip()
        if name and name not in os.environ:
            os.environ[name] = value.strip().strip("\"'")


def main():
    parser = argparse.ArgumentParser(prog="datasheet-parser")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract")
    extract.add_argument("document", type=Path)
    extract.add_argument("--template", choices=("motor", "actuator", "sensor"), default="motor")
    extract.add_argument("--route", choices=FIXED_ROUTES)
    extract.add_argument("--mode", choices=EXECUTION_MODES, default="minimum_cost")
    extract.add_argument("--part", help="Exact product part or variant, such as a winding selection.")
    extract.add_argument("--vision-model")
    extract.add_argument("--budget-ledger", type=Path, default=Path("benchmarks/run/openrouter-run.sqlite"))
    extract.add_argument("--budget-id", default="schematicai-real-data")
    extract.add_argument("--max-run-cost-usd", type=float, default=1.75)
    benchmark = commands.add_parser("benchmark")
    benchmark.add_argument("manifest", type=Path)
    benchmark.add_argument("--output", type=Path, default=Path("benchmarks/results/latest.json"))
    benchmark.add_argument("--local-only", action="store_true",
                           help="Skip OpenRouter requests and the adaptive vision arm.")
    benchmark.add_argument("--skip-paddle", action="store_true",
                           help="Omit forced PaddleOCR when it is being measured in its worker image.")
    benchmark.add_argument("--vision-model")
    benchmark.add_argument("--budget-ledger", type=Path, default=Path("benchmarks/run/openrouter-run.sqlite"))
    benchmark.add_argument("--budget-id", default="schematicai-real-data")
    benchmark.add_argument("--max-run-cost-usd", type=float, default=1.75)
    benchmark.add_argument("--split", choices=("development", "holdout"))
    benchmark.add_argument("--ids", help="Optional comma-separated manifest IDs for a bounded development run.")
    benchmark.add_argument("--max-pages", type=int, default=10)
    benchmark.add_argument("--allow-paid", action="store_true")
    benchmark.add_argument("--max-cost-per-document-usd", type=float, default=0.015)
    benchmark.add_argument("--vision-max-pages", type=int, default=2)
    benchmark.add_argument("--max-prompt-price-per-million", type=float, default=0.25)
    benchmark.add_argument("--max-completion-price-per-million", type=float, default=1.50)
    args = parser.parse_args()
    if not 0 < args.max_run_cost_usd <= 2:
        parser.error("--max-run-cost-usd must be greater than zero and no more than 2.")
    os.environ["SCHEMATICAI_RUN_BUDGET_PATH"] = str(args.budget_ledger.resolve())
    os.environ["SCHEMATICAI_RUN_BUDGET_ID"] = args.budget_id
    os.environ["SCHEMATICAI_RUN_BUDGET_USD"] = str(args.max_run_cost_usd)
    if args.command == "extract":
        if args.vision_model:
            os.environ["SCHEMATICAI_VISION_MODEL"] = args.vision_model
        print(json.dumps(Pipeline().run(args.document, template(args.template), args.route,
                                        selected_part=args.part, mode=args.mode), indent=2))
    elif args.command == "benchmark":
        _load_local_env()
        if args.max_pages < 1 or args.vision_max_pages < 1:
            parser.error("Page limits must be positive.")
        if not 0 < args.max_cost_per_document_usd <= args.max_run_cost_usd:
            parser.error("The per-document allowance must fit inside the run budget.")
        if args.vision_model:
            os.environ["SCHEMATICAI_VISION_MODEL"] = args.vision_model
        if args.allow_paid:
            os.environ["SCHEMATICAI_VISION_ALLOW_PAID"] = "true"
        os.environ["SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD"] = str(
            args.max_cost_per_document_usd)
        os.environ["SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION"] = str(
            args.max_prompt_price_per_million)
        os.environ["SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION"] = str(
            args.max_completion_price_per_million)
        os.environ["SCHEMATICAI_VISION_MAX_PAGES"] = str(args.vision_max_pages)
        report = run_benchmark(args.manifest, args.output,
                               include_vision=not args.local_only,
                               include_paddle=not args.skip_paddle,
                               split=args.split, page_limit=args.max_pages,
                               document_ids=(set(filter(None, args.ids.split(",")))
                                             if args.ids else None))
        print(json.dumps({"report": str(args.output.resolve()),
                          "documents": report["document_count"],
                          "arms": report["arm_count"], "split": report["split"],
                          "manifest_sha256": report["manifest_sha256"],
                          "provider_budget": report.get("provider_budget")}, indent=2))


if __name__ == "__main__":
    main()
