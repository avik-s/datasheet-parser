"""Celery workers and recovery dispatcher."""

import logging
import json
import os
import threading
import time
from uuid import uuid4
from functools import lru_cache

from celery import Celery
from redis import Redis
from sqlalchemy.exc import SQLAlchemyError

from datasheet_parser.pipeline import Pipeline
from datasheet_parser.storage import Session, Job, claim, document_path, fail, finish, now, recover, renew

logger = logging.getLogger(__name__)
redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
celery = Celery("schematicai", broker=redis_url)
broker = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=1)
celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={"visibility_timeout": 86400},
    beat_schedule={"dispatch": {"task": "schematicai.dispatch", "schedule": 15.0}},
    task_ignore_result=True,
    broker_connection_timeout=1,
    task_publish_retry=False,
)


@lru_cache(maxsize=1)
def worker_pipeline() -> Pipeline:
    """Reuse local extraction engines for this single-concurrency worker process."""
    return Pipeline()


def enqueue(job_id: str):
    key = "schematicai:dispatch:" + job_id
    if broker.set(key, "pending", nx=True, ex=300):
        try:
            process.apply_async(args=[job_id], retry=False)
        except Exception:
            broker.delete(key)
            raise


@celery.task(name="schematicai.dispatch")
def dispatch():
    for job_id in recover():
        if broker.llen("celery") >= 1000:
            break
        enqueue(job_id)


@celery.task(name="schematicai.process")
def process(job_id: str):
    token = str(uuid4())
    if not claim(job_id, token):
        return
    try:
        broker.delete("schematicai:dispatch:" + job_id)
    except Exception:
        logger.exception("Could not clear dispatch marker for %s", job_id)
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(30):
            try:
                if not renew(job_id, token):
                    return
            except SQLAlchemyError:
                logger.exception("Lease renewal failed for %s", job_id)

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        with Session() as session:
            job = session.get(Job, job_id)
            schema = job.schema
            selected_part = schema.get("x-requested-part")
            queue_seconds = max(0, (now() - job.created_at).total_seconds())
        extraction_start = time.perf_counter()
        result = worker_pipeline().run(document_path(job_id), schema, selected_part=selected_part)
        extraction_seconds = time.perf_counter() - extraction_start
        result.setdefault("timing", {}).update(queue_seconds=queue_seconds,
                                                extraction_seconds=extraction_seconds)
        commit_start = time.perf_counter()
        if finish(job_id, token, result):
            logger.info(json.dumps({"event": "document_completed", "job_id": job_id,
                                    "queue_seconds": queue_seconds,
                                    "extraction_seconds": extraction_seconds,
                                    "commit_seconds": time.perf_counter() - commit_start,
                                    "pages": result["pages"], "attempts": result["attempts"]}))
    except Exception as error:
        logger.exception("Processing failed for %s", job_id)
        fail(job_id, token, str(error))
    finally:
        stop.set()
        thread.join(timeout=2)
