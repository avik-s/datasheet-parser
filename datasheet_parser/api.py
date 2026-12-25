"""Local document review API."""

import shutil
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from jsonschema import Draft202012Validator, SchemaError, ValidationError
from pydantic import BaseModel, Field as PydanticField
from sqlalchemy import select

from datasheet_parser.engines.pages import preview
from datasheet_parser.pipeline import EXECUTION_MODES
from datasheet_parser.specs import TEMPLATES, template, validate_schema
from datasheet_parser.storage import DATA, Job, Revision, Session, document_path, initialize, now

MAX_BYTES = 25 * 1024 * 1024
logger = logging.getLogger(__name__)


def enqueue_after_commit(job_id: str):
    try:
        from datasheet_parser.tasks import enqueue
        enqueue(job_id)
    except Exception:
        logger.exception("Immediate dispatch failed for %s; scheduled recovery will retry", job_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize()
    yield


app = FastAPI(title="SchematicAI", version="1.0", lifespan=lifespan)


@app.get("/health/ready")
def ready():
    import os
    from redis import Redis
    from sqlalchemy import text
    try:
        with Session() as session:
            session.execute(text("SELECT id FROM jobs LIMIT 1"))
            session.execute(text("SELECT job_id FROM revisions LIMIT 1"))
        Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"),
                       socket_connect_timeout=2, socket_timeout=2).ping()
    except Exception as error:
        raise HTTPException(503, "Database or broker unavailable.") from error
    return {"status": "ready"}


def get_job(session, job_id: UUID) -> Job:
    job = session.get(Job, str(job_id))
    if not job:
        raise HTTPException(404, "Document not found.")
    return job


def describe(job: Job) -> dict:
    return {"id": job.id, "filename": job.filename, "status": job.status,
            "attempts": job.attempts, "error": job.error, "created_at": job.created_at,
            "selected_part": job.schema.get("x-requested-part"),
            "updated_at": job.updated_at, "schema": job.schema}


@app.get("/v1/templates")
def templates():
    return {name: template(name) for name in TEMPLATES}


@app.post("/v1/documents", status_code=202)
def upload(background_tasks: BackgroundTasks, file: UploadFile = File(...), template_name: str = Form("motor"),
           custom_schema: str | None = Form(None), selected_part: str | None = Form(None),
           execution_mode: str = Form("minimum_cost")):
    import json
    try:
        schema = validate_schema(json.loads(custom_schema) if custom_schema else template(template_name))
    except (ValueError, KeyError, TypeError, SchemaError) as error:
        raise HTTPException(422, "Invalid extraction schema.") from error
    if execution_mode not in EXECUTION_MODES:
        raise HTTPException(422, "Choose a supported extraction mode.")
    schema["x-execution-mode"] = execution_mode
    selected_part = (selected_part or "").strip()
    if len(selected_part) > 100 or any(ord(char) < 32 for char in selected_part):
        raise HTTPException(422, "Part number must be at most 100 printable characters.")
    if selected_part:
        schema["x-requested-part"] = selected_part
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".pdf", ".png", ".jpg", ".jpeg"):
        raise HTTPException(415, "Upload a PDF, PNG or JPEG.")
    job_id = str(uuid4())
    directory = DATA / job_id
    directory.mkdir(parents=True)
    path = directory / ("original" + suffix)
    try:
        size = 0
        with path.open("wb") as target:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "File exceeds 25 MiB.")
                target.write(chunk)
        with path.open("rb") as source:
            header = source.read(8)
        valid_header = (
            suffix == ".pdf" and header.startswith(b"%PDF-")
            or suffix == ".png" and header.startswith(b"\x89PNG\r\n\x1a\n")
            or suffix in (".jpg", ".jpeg") and header.startswith(b"\xff\xd8\xff")
        )
        if not valid_header:
            raise HTTPException(415, "File contents do not match its extension.")
        with pymupdf.open(path) as document:
            if not document.is_pdf and document.metadata.get("format") != "Image":
                raise HTTPException(415, "File contents do not match its extension.")
            if not 1 <= len(document) <= 100 or document.needs_pass:
                raise HTTPException(422, "Upload an unlocked document with 1 to 100 pages.")
        with Session.begin() as session:
            job = Job(id=job_id, filename=Path(file.filename).name[:255], schema=schema)
            session.add(job)
            session.flush()
            result = describe(job)
        background_tasks.add_task(enqueue_after_commit, job_id)
        return result
    except HTTPException:
        shutil.rmtree(directory)
        raise
    except Exception as error:
        shutil.rmtree(directory)
        raise HTTPException(422, "Document could not be stored or opened.") from error


@app.get("/v1/documents")
def documents():
    with Session() as session:
        return [describe(job) for job in session.scalars(select(Job).order_by(Job.created_at.desc()))]


@app.get("/v1/documents/{job_id}")
def document(job_id: UUID):
    with Session() as session:
        return describe(get_job(session, job_id))


class PartSelection(BaseModel):
    selected_part: str | None = None


@app.put("/v1/documents/{job_id}/part")
def select_part(job_id: UUID, selection: PartSelection):
    part = (selection.selected_part or "").strip()
    if len(part) > 100 or any(ord(char) < 32 for char in part):
        raise HTTPException(422, "Part number must be at most 100 printable characters.")
    with Session.begin() as session:
        job = session.get(Job, str(job_id), with_for_update=True)
        if not job:
            raise HTTPException(404, "Document not found.")
        if job.status in ("queued", "running"):
            raise HTTPException(409, "Wait for the current extraction to finish before changing the part.")
        schema = dict(job.schema)
        if part:
            schema["x-requested-part"] = part
        else:
            schema.pop("x-requested-part", None)
        job.schema = schema
        job.status = "queued"
        job.attempts = 0
        job.error = None
        job.lease_token = None
        job.lease_until = None
        job.updated_at = now()
        saved = describe(job)
    enqueue_after_commit(str(job_id))
    return saved


@app.get("/v1/documents/{job_id}/result")
def result(job_id: UUID):
    with Session() as session:
        job = get_job(session, job_id)
        revision = session.scalars(select(Revision).where(Revision.job_id == str(job_id))
                                   .order_by(Revision.number.desc())).first()
        if not revision:
            raise HTTPException(409, "Result is not ready.")
        return {"revision": revision.number, **revision.result,
                "requested_part": revision.result.get("requested_part") or job.schema.get("x-requested-part")}


@app.get("/v1/documents/{job_id}/revisions")
def revisions(job_id: UUID):
    with Session() as session:
        get_job(session, job_id)
        return [{"revision": revision.number, "created_at": revision.created_at}
                for revision in session.scalars(select(Revision).where(Revision.job_id == str(job_id))
                                                .order_by(Revision.number.desc()))]


@app.get("/v1/documents/{job_id}/revisions/{number}")
def revision_result(job_id: UUID, number: int):
    with Session() as session:
        job = get_job(session, job_id)
        revision = session.get(Revision, (str(job_id), number))
        if not revision:
            raise HTTPException(404, "Revision not found.")
        return {"revision": revision.number, **revision.result,
                "requested_part": revision.result.get("requested_part") or job.schema.get("x-requested-part")}


@app.get("/v1/documents/{job_id}/pages/{page}")
def page_image(job_id: UUID, page: int):
    with Session() as session:
        get_job(session, job_id)
    try:
        image = preview(document_path(str(job_id)), page)
    except IndexError as error:
        raise HTTPException(404, "Page not found.") from error
    return Response(image, media_type="image/png")


class Correction(BaseModel):
    revision: int
    values: dict[str, float | str | None]
    candidate_ids: dict[str, str] = PydanticField(default_factory=dict)


@app.put("/v1/documents/{job_id}/corrections")
def correct(job_id: UUID, correction: Correction):
    import copy
    with Session.begin() as session:
        job = session.get(Job, str(job_id), with_for_update=True)
        if not job:
            raise HTTPException(404, "Document not found.")
        revision = session.scalars(select(Revision).where(Revision.job_id == str(job_id))
                                   .order_by(Revision.number.desc())).first()
        if not revision or revision.number != correction.revision:
            raise HTTPException(409, "Refresh the latest revision before editing.")
        result = copy.deepcopy(revision.result)
        for name, value in correction.values.items():
            prop = job.schema["properties"].get(name)
            if not prop:
                raise HTTPException(422, f"Unknown field {name}.")
            try:
                if value is not None:
                    Draft202012Validator(prop).validate(value)
            except ValidationError as error:
                raise HTTPException(422, f"Invalid value for {name}.") from error
            field = result["fields"][name]
            option = None
            candidate_id = correction.candidate_ids.get(name)
            if candidate_id:
                option = next((item for item in field.get("candidates", [])
                               if item.get("id") == candidate_id), None)
                if option is None or option["value"] != value:
                    raise HTTPException(422, f"Candidate does not match the selected value for {name}.")
            elif field["value"] != value:
                matches = [item for item in field.get("candidates", []) if item["value"] == value]
                option = matches[0] if len(matches) == 1 else None
            if field["value"] != value or candidate_id:
                field.update(value=value, raw=option["raw"] if option else None,
                             candidate_id=option.get("id") if option else None,
                             issues=[], reviewed=True)
        for low, high in (("temperature_min", "temperature_max"), ("pressure_range_min", "pressure_range_max")):
            fields = result["fields"]
            if low in fields and high in fields:
                a, b = fields[low]["value"], fields[high]["value"]
                if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a > b:
                    raise HTTPException(422, "Minimum exceeds maximum.")
        number = revision.number + 1
        session.add(Revision(job_id=str(job_id), number=number, result=result))
        return {"revision": number, **result}


@app.get("/v1/documents/{job_id}/export")
def export(job_id: UUID, format: str = "json"):
    import csv
    import io
    import json
    data = result(job_id)
    if format == "json":
        content, media = json.dumps(data, indent=2), "application/json"
    elif format == "csv":
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["requested_part", "field", "value", "unit", "page", "quote", "reviewed", "issues", "context", "part", "bbox"])
        for name, field in data["fields"].items():
            source = (field.get("raw") or {}).get("source") or {}
            value = field["value"]
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            writer.writerow([data.get("requested_part"), name, value, field["unit"], source.get("page"),
                             _csv_text(source.get("quote")), field.get("reviewed", False), "; ".join(field["issues"]),
                             _csv_text(source.get("context")), _csv_text(source.get("part")), source.get("bbox")])
        content, media = stream.getvalue(), "text/csv"
    else:
        raise HTTPException(422, "Choose json or csv.")
    return Response(content, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{job_id}.{format}"'})


@app.get("/v1/batch/export")
def export_batch(ids: list[UUID] = Query(min_length=1, max_length=100)):
    import csv
    import io

    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["document_id", "filename", "status", "revision", "requested_part", "field", "value",
                     "unit", "page", "quote", "reviewed", "issues", "context", "part", "bbox"])
    with Session() as session:
        for job_id in dict.fromkeys(ids):
            job = get_job(session, job_id)
            revision = session.scalars(select(Revision).where(Revision.job_id == str(job_id))
                                       .order_by(Revision.number.desc())).first()
            if not revision:
                writer.writerow([job.id, _csv_text(job.filename), job.status, "",
                                 job.schema.get("x-requested-part")] + [""] * 10)
                continue
            for name, field in revision.result["fields"].items():
                source = (field.get("raw") or {}).get("source") or {}
                writer.writerow([job.id, _csv_text(job.filename), job.status, revision.number,
                                 revision.result.get("requested_part") or job.schema.get("x-requested-part"),
                                 _csv_text(name), _csv_text(field.get("value")), field.get("unit"),
                                 source.get("page"), _csv_text(source.get("quote")),
                                 field.get("reviewed", False), _csv_text("; ".join(field.get("issues", []))),
                                 _csv_text(source.get("context")), _csv_text(source.get("part")), source.get("bbox")])
    return Response(stream.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="datasheet-parser-batch.csv"'})


def _csv_text(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


@app.post("/v1/documents/{job_id}/retry", status_code=202)
def retry_document(job_id: UUID, background_tasks: BackgroundTasks):
    with Session.begin() as session:
        job = session.get(Job, str(job_id), with_for_update=True)
        if not job:
            raise HTTPException(404, "Document not found.")
        if job.status != "failed":
            raise HTTPException(409, "Only failed documents can be retried.")
        job.status = "queued"
        job.attempts = 0
        job.error = None
        job.lease_token = None
        job.lease_until = None
        result = describe(job)
    background_tasks.add_task(enqueue_after_commit, str(job_id))
    return result
