# Datasheet Parser

Datasheet Parser turns engineering datasheets into reviewable specifications with
page citations. It runs locally with a web interface, an API, PostgreSQL, Redis,
and a Celery worker. Searchable PDFs use native text and table geometry.
Scanned pages and images use local PaddleOCR. No hosted inference API is required.

## Start

Install Docker Desktop with Compose, then run

```sh
./scripts/start-local.sh
```

Open [the review interface](http://localhost:3000) or
[API documentation](http://localhost:8000/docs). The first OCR job may download
model weights into Docker volumes and can take much longer than a searchable
PDF. The worker is limited to five CPUs and five numerical threads. It reuses
lightweight processes and recycles them after 25 tasks or when memory exceeds
1,500,000 KiB. This limit is checked after a task finishes.

Upload the synthetic files in `examples/demo/` to try the app without external
datasheets. Choose the matching motor, actuator, or sensor template. Select a
part number when a datasheet covers multiple products or variants. Datasheet Parser
keeps alternative table values available and abstains when the selected part
does not resolve a single value. Select a completed document to inspect its
citation and page preview. Edit a field and save to create a revision. The
revision selector opens earlier versions.
Export a single document as JSON or CSV, or export completed documents as a
batch CSV. Custom JSON schemas may specify `description`, `x-unit`, and
`required` fields.

Uploads support PDF, PNG, and JPEG, up to 25 MiB and 30 pages per file.
The local stack stores files and revisions in named volumes.

```sh
docker compose ps
docker compose logs -f worker beat
docker compose down
```

The last command retains data. The `-v` option deletes the stack's volumes,
including stored documents. After changing Python code, restart the API,
worker, and Beat. Rebuild when dependencies or frontend code change.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/v1/templates` | Built-in schemas |
| POST | `/v1/documents` | Multipart upload with `file`, `template_name`, optional `custom_schema` and `selected_part` |
| GET | `/v1/documents` | List jobs |
| GET | `/v1/documents/{id}` | Job status |
| GET | `/v1/documents/{id}/result` | Latest result |
| GET | `/v1/documents/{id}/pages/{page}` | One-based page preview |
| GET | `/v1/documents/{id}/revisions/{number}` | Earlier result |
| PUT | `/v1/documents/{id}/part` | Select a part number and reprocess the document |
| PUT | `/v1/documents/{id}/corrections` | Save a revision with `revision`, `values`, and optional exact `candidate_ids` |
| POST | `/v1/documents/{id}/retry` | Retry a failed job |
| GET | `/v1/documents/{id}/export?format=csv` | Single CSV or JSON export |
| GET | `/v1/batch/export?ids=...` | Batch CSV with repeated `ids` |

```sh
curl -F file=@examples/demo/motor.pdf -F template_name=motor http://localhost:8000/v1/documents
```

Jobs are persisted before dispatch. Beat retries queued jobs and recovers
expired worker leases. A stale worker cannot overwrite a replacement's result.
The lease lasts ten minutes and renews during processing.

When a field has several candidates, the review UI shows the value's part and
source evidence. Corrections can include the candidate's stable `id` in
`candidate_ids` so the saved revision keeps the exact citation chosen by the
reviewer. Reprocessing a document for a different part appends a new revision.

## Verification

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[test]'
python -m pytest -q
(cd frontend && npm ci && npm run build)
docker compose config --quiet
```

## Benchmark snapshot

Datasheet Parser was compared with Gemini 3.1 Flash-Lite through OpenRouter on
two sets of 24 searchable motor datasheets. Each PDF had one selected motor and
four reviewed values: voltage, speed, torque, and current. Both systems received
the same PDF, selected model, and requested fields.

| Cohort | Datasheet Parser | Gemini 3.1 Flash-Lite | Median PDF-to-CSV |
| --- | ---: | ---: | ---: |
| FAULHABER | 96/96 correct | 96/96 correct | 1.05 s vs. 2.79 s |
| Fresh Maxon | 92/96 correct | 90/96 correct | 1.05 s vs. 2.58 s |

The Maxon run's local median was 59% lower. Hosted API charges were about
$0.05 for that cohort; the FAULHABER cohort cost about $0.06. These are narrow
single-manufacturer evaluations of searchable PDFs. They do not establish
performance on scans, other manufacturers, or arbitrary document types. Local
hardware, electricity, and engineering time are excluded from the cost figures.

## Licensing

Datasheet Parser is distributed under AGPL-3.0. PyMuPDF offers AGPL and commercial
licenses. Datasheets remain the property of their owners. Review each source's
terms before redistributing its contents.
