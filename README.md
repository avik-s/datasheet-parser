# Datasheet Parser

Datasheet Parser turns motor, actuator, and sensor PDFs into specifications a
person can review. It keeps a citation with each accepted value, supports part
selection and correction history, and exports JSON or CSV. Local extraction is
the default. OpenRouter vision is an optional fallback for selected modes.

![Datasheet Parser review screen](docs/images/datasheet-parser-review.png)

## Try the app

Start the local stack with Docker Compose:

```sh
./scripts/start-local.sh
```

Open [the review app](http://localhost:3000). Upload one of the bundled files in
[`examples/demo/`](examples/demo/), choose its matching template, then open the
completed result to inspect values and page citations. Change a value and save
to create a revision. Export the reviewed result as JSON or CSV. The demo uses
synthetic PDFs and needs no API key.

The local app stores documents and revisions in Docker volumes. `docker compose
down` keeps that data. `docker compose down -v` deletes it.

## How it works

- PyMuPDF reads searchable text and table geometry. Local OCR handles scans.
- Part and winding selection bind candidates to the right product variant.
- Field values are checked against page evidence, units, and the selected part.
- Review corrections become revisions with stable candidate IDs and citations.
- OpenRouter vision can propose values for unresolved fields. The same evidence
  checks apply, and unverified proposals stay visible as suggestions.

The app accepts PDF, PNG, and JPEG uploads up to 25 MiB and 100 pages. It
extracts the first 30 pages by default and reports when a file is longer. The
Python API, CLI, Celery worker, and Next.js interface share the same pipeline.
The stack includes FastAPI, PostgreSQL, Redis, PyMuPDF, Tesseract, PaddleOCR,
React, TypeScript, and Docker Compose.

## Verify it

Install the Python and frontend dependencies, then run the unit suite, build,
and Compose validation:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[test]'
python -m pytest -q
(cd frontend && npm ci && npm run build)
docker compose config --quiet
```

The real-data browser suite uses an isolated Docker Compose project and an
offline OpenRouter-compatible stub. It uploads motor, actuator, sensor, and
image-only scan fixtures, checks citations and part warnings, saves a
correction, and reads JSON and CSV exports. It does not need an OpenRouter key.
Install Playwright Chromium once, then run:

```sh
(cd frontend && npx playwright install chromium)
./scripts/test_e2e.sh
```

The separate live-provider check is opt-in and uses the configured shared spend
ledger:

```sh
./scripts/test_live_vision.sh
```

## Benchmark evidence

The repository includes 30 hash-pinned manufacturer PDFs across motors,
actuators, and sensors. The current 18-document regression cohort has 101
labels, including 68 values present in the sources. The local pipeline matched
all 68 present values and citations, left all 33 absent values blank, and made
no false fills or wrong-part accepts. Three documents reached the shared
10-page cap. This cohort informed parser and annotation fixes, so it is
regression coverage rather than an independent accuracy evaluation.

See [`benchmarks/README.md`](benchmarks/README.md) for the comparison and exact
reproduction command. The benchmark is local-only by default in the documented
command and makes no provider requests. See
[`docs/real-data-demo.md`](docs/real-data-demo.md) for a manual
walkthrough of review and export on real datasheets.

## License

Datasheet Parser is distributed under AGPL-3.0. PyMuPDF offers AGPL and
commercial licenses. Manufacturer datasheets remain the property of their
owners; check source terms before redistributing them.
