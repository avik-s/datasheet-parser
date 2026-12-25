"""Run in the isolated Compose rehearsal API container against PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select, update

from datasheet_parser.storage import Job, Revision, Session, claim, fail, finish, initialize, now, recover


def main():
    initialize()
    job_id = str(uuid4())
    other = str(uuid4())
    with Session.begin() as session:
        for identifier in (job_id, other):
            session.add(Job(id=identifier, filename="integration.pdf", schema={}))

    tokens = [str(uuid4()) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        claimed = list(pool.map(lambda token: claim(job_id, token), tokens))
    assert sum(claimed) == 1
    owner = tokens[claimed.index(True)]
    with Session.begin() as session:
        session.execute(update(Job).where(Job.id == job_id).values(lease_until=now() - timedelta(seconds=1)))
    assert job_id in recover()
    assert not finish(job_id, owner, {"fields": {}})
    replacement = str(uuid4())
    assert claim(job_id, replacement)
    assert finish(job_id, replacement, {"fields": {}})
    assert not finish(job_id, replacement, {"fields": {}})
    with Session() as session:
        assert len(session.scalars(select(Revision).where(Revision.job_id == job_id)).all()) == 1
        assert session.get(Job, other).status == "queued"

    for _ in range(3):
        token = str(uuid4())
        assert claim(other, token)
        fail(other, token, "simulated timeout")
    assert not claim(other, str(uuid4()))
    with Session() as session:
        assert session.get(Job, other).status == "failed"
    print("PostgreSQL claim, recovery, stale writes and retry checks passed.")


if __name__ == "__main__":
    main()
