"""Persistent job state and extraction revisions."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text, create_engine, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


DATA = Path(os.getenv("DATA_DIR", "./data")).resolve()
engine = create_engine(os.getenv("DATABASE_URL", "sqlite:///./data/schematicai.db"),
                       pool_pre_ping=True)
Session = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    schema: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    error: Mapped[str | None] = mapped_column(Text)


class Revision(Base):
    __tablename__ = "revisions"

    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


def initialize() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)


def document_path(job_id: str) -> Path:
    return next((DATA / job_id).glob("original.*"))


def claim(job_id: str, token: str) -> bool:
    with Session.begin() as session:
        statement = update(Job).where(
            Job.id == job_id, Job.status == "queued", Job.attempts < 3
        ).values(status="running", attempts=Job.attempts + 1, lease_token=token,
                 lease_until=now() + timedelta(minutes=10), updated_at=now(), error=None)
        return session.execute(statement).rowcount == 1


def renew(job_id: str, token: str) -> bool:
    with Session.begin() as session:
        statement = update(Job).where(Job.id == job_id, Job.status == "running",
                                      Job.lease_token == token).values(
            lease_until=now() + timedelta(minutes=10), updated_at=now())
        return session.execute(statement).rowcount == 1


def finish(job_id: str, token: str, result: dict) -> bool:
    with Session.begin() as session:
        statement = update(Job).where(Job.id == job_id, Job.status == "running",
                                      Job.lease_token == token).values(
            status="completed", lease_until=None, lease_token=None, updated_at=now())
        if session.execute(statement).rowcount != 1:
            return False
        latest = session.scalars(select(Revision.number).where(Revision.job_id == job_id)
                                 .order_by(Revision.number.desc())).first() or 0
        session.add(Revision(job_id=job_id, number=latest + 1, result=result))
        return True


def fail(job_id: str, token: str, error: str) -> None:
    with Session.begin() as session:
        job = session.get(Job, job_id, with_for_update=True)
        if job and job.status == "running" and job.lease_token == token:
            job.status = "queued" if job.attempts < 3 else "failed"
            job.error = error[:1000]
            job.lease_token = None
            job.lease_until = None
            job.updated_at = now()


def recover() -> list[str]:
    with Session.begin() as session:
        expired = session.scalars(select(Job).where(Job.status == "running",
                                                     Job.lease_until < now()).with_for_update()).all()
        for job in expired:
            job.status = "queued" if job.attempts < 3 else "failed"
            job.error = "Worker lease expired."
            job.lease_token = None
            job.lease_until = None
            job.updated_at = now()
        return list(session.scalars(select(Job.id).where(Job.status == "queued")))
