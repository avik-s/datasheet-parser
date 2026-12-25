# regression benchmark

The manifest pins 30 public manufacturer PDFs across motors, actuators, and
sensors. It separates 12 development documents and 18 holdout documents by
publisher and template family. The image-only MPX5700 fixture is a separate
scan check and is not counted in the 30-document set.

The latest local regression run used the 18-document holdout split, the pinned
manifest hash below, and a 10-page limit. It matched all 68 labeled present
values and citations, left all 33 labeled absent values blank, and made no
false fills or wrong-part accepts. Three documents reached the page limit. The
cohort was used during parser and annotation fixes, so these figures measure
regression behavior and are not independent accuracy evidence.

| Measure | Result |
| --- | ---: |
| Documents | 18 |
| Labeled fields | 101 |
| Present values matched with citations | 68 / 68 |
| Absent values correctly left blank | 33 / 33 |
| False fills | 0 |
| Wrong-part accepts | 0 |
| Partial runs at the 10-page cap | 3 |
| Manifest SHA-256 | `5c6cb5f53219e14846b2c09cf9ad37052a1e8bbe579d58043b600920a733ce4d` |

## Reproduce

Install the project and its test dependencies, then fetch and verify the
hash-pinned sources:

```sh
pip install -e '.[test]'
python scripts/fetch_benchmark_data.py
python scripts/validate_benchmark_dataset.py
datasheet-parser benchmark benchmarks/manifest.jsonl \
  --output benchmarks/results/holdout-verified.json \
  --split holdout --local-only --skip-paddle
```

The run writes JSON and CSV files beneath `benchmarks/results/`, which is
ignored by Git. `--local-only` skips adaptive vision and makes no provider
requests. `--skip-paddle` keeps this command suitable for a normal development
machine without the separate worker image.

The `local` arm is the production local extraction pipeline. The `pymupdf` arm
is a native-text comparison with table extraction, and the `v0_1_baseline` arm
is a pinned historical baseline. The arm name `pymupdf` does not mean that it
uses only raw text extraction.

For the upload, review, correction, and export walkthrough, see
[`../docs/real-data-demo.md`](../docs/real-data-demo.md). Raw
manufacturer PDFs and generated reports stay outside Git.
