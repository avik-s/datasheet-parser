# real-data demo

This walkthrough shows the upload, review, correction, and export flow on one
real manufacturer PDF from each category. It uses a local-only mode by default.

## Prepare the files and app

Fetch the public PDFs and verify their pinned hashes:

```sh
python scripts/fetch_benchmark_data.py
```

Start the local application:

```sh
./scripts/start-local.sh
```

Open <http://localhost:3000>. The example files are in
`benchmarks/datasets/source/` and remain outside Git.

## Review one file from each category

1. Upload `faulhaber-2342-cr.pdf`, choose the motor template, select the full
   model `2342S024CR`, and keep `minimum_cost`. The PDF prints the shared
   `2342 S` prefix and the `024 CR` column suffix; their combination selects
   the native table column. Review the accepted value and its cited page.
2. The short suffix `024 CR` alone leaves those table values unaccepted because
   it does not identify the complete bound model. For a human-review pass,
   upload the same file with that suffix and enter the verified `24` V value,
   save the correction, and confirm the new revision. Open its JSON and CSV
   exports and check the reviewed value and its citation.
3. Upload `actuonix-l12.pdf`, choose the actuator template, select `L12`, and
   review the operating temperature and variant warning.
4. Upload `bosch-bmp390.pdf`, choose the sensor template, select `BMP390`, and
   review the pressure range and temperature values. The source has 59 pages;
   the default extraction examines the first 30 and reports the truncation.

## Check the image-only scan route

The separate `benchmarks/datasets/scan/mpx5700-page-2-image-only.pdf` fixture
contains no embedded text. To test the opt-in vision route, select the sensor
template, `MPX5700`, and `balanced`. Configure the worker with the approved
OpenRouter model and shared budget ledger before submitting it. The scan result
must show a live vision attempt. The pressure value is accepted only when its
page evidence independently supports it. Unsupported output stays unaccepted
under unverified suggestions; a failed provider request leaves the field blank
and shows a route-failure warning.

## Repeat the browser test

The keyless browser test runs against an isolated Compose stack with an offline
provider stub. It checks real-file upload, citations, corrections, revision
history, JSON/CSV export, and the image-only scan flow, then removes only that
test stack and its volumes:

```sh
bash scripts/test_e2e.sh
```

It requires Docker and installed Playwright Chromium. The stubbed scan does
not need an OpenRouter key. The separate live-provider browser test uses the
existing per-document and shared run limits:

```sh
bash scripts/test_live_vision.sh
```
