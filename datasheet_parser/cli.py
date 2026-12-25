"""Command line entry point for datasheet extraction."""

import argparse
import json
from pathlib import Path

from datasheet_parser.pipeline import Pipeline, ROUTES
from datasheet_parser.specs import template


def main():
    parser = argparse.ArgumentParser(prog="datasheet-parser")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract")
    extract.add_argument("document", type=Path)
    extract.add_argument("--template", choices=("motor", "actuator", "sensor"), default="motor")
    extract.add_argument("--route", choices=ROUTES)
    args = parser.parse_args()
    if args.command == "extract":
        print(json.dumps(Pipeline().run(args.document, template(args.template), args.route), indent=2))


if __name__ == "__main__":
    main()
