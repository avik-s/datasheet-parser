"""Persistent, process-safe spend reservations for one OpenRouter evaluation run."""

import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path


class BudgetExceeded(RuntimeError):
    """The run has no remaining budget for another provider request."""


class VisionBudgetLedger:
    def __init__(self, path: Path, run_id: str, budget_usd: float):
        if not run_id or budget_usd <= 0:
            raise ValueError("A run ID and positive budget are required.")
        self.path = Path(path)
        self.run_id = run_id
        self.budget_usd = budget_usd
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS vision_budget_runs (
                       run_id TEXT PRIMARY KEY,
                       budget_usd REAL NOT NULL,
                       created_at REAL NOT NULL
                   )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS vision_budget_requests (
                       request_id TEXT PRIMARY KEY,
                       run_id TEXT NOT NULL,
                       reserved_usd REAL NOT NULL,
                       actual_usd REAL,
                       status TEXT NOT NULL,
                       generation_id TEXT,
                       updated_at REAL NOT NULL,
                       FOREIGN KEY (run_id) REFERENCES vision_budget_runs(run_id)
                   )"""
            )
            row = connection.execute(
                "SELECT budget_usd FROM vision_budget_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO vision_budget_runs VALUES (?, ?, ?)",
                    (run_id, budget_usd, time.time()),
                )
            elif abs(float(row[0]) - budget_usd) > 1e-9:
                raise ValueError("The saved run ledger has a different budget.")

    def reserve(self, estimated_usd: float) -> str:
        if estimated_usd <= 0:
            raise ValueError("A positive request reservation is required.")
        request_id = str(uuid.uuid4())
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            committed, pending = connection.execute(
                """SELECT
                       COALESCE(SUM(CASE WHEN status = 'settled' THEN actual_usd ELSE 0 END), 0),
                       COALESCE(SUM(CASE WHEN status IN ('reserved', 'uncertain')
                                         THEN reserved_usd ELSE 0 END), 0)
                   FROM vision_budget_requests WHERE run_id = ?""",
                (self.run_id,),
            ).fetchone()
            if float(committed) + float(pending) + estimated_usd > self.budget_usd + 1e-9:
                raise BudgetExceeded("The SchematicAI run spend limit would be exceeded.")
            connection.execute(
                "INSERT INTO vision_budget_requests VALUES (?, ?, ?, NULL, 'reserved', NULL, ?)",
                (request_id, self.run_id, estimated_usd, time.time()),
            )
            connection.commit()
            return request_id
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def settle(self, request_id: str, actual_usd: float, generation_id: str | None = None) -> None:
        if actual_usd < 0:
            raise ValueError("A provider charge cannot be negative.")
        with closing(self._connect()) as connection:
            connection.execute(
                """UPDATE vision_budget_requests
                   SET status = 'settled', actual_usd = ?, generation_id = ?, updated_at = ?
                   WHERE request_id = ? AND run_id = ? AND status IN ('reserved', 'uncertain')""",
                (actual_usd, generation_id, time.time(), request_id, self.run_id),
            )

    def release(self, request_id: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """UPDATE vision_budget_requests
                   SET status = 'released', updated_at = ?
                   WHERE request_id = ? AND run_id = ? AND status = 'reserved'""",
                (time.time(), request_id, self.run_id),
            )

    def mark_uncertain(self, request_id: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                """UPDATE vision_budget_requests
                   SET status = 'uncertain', updated_at = ?
                   WHERE request_id = ? AND run_id = ? AND status = 'reserved'""",
                (time.time(), request_id, self.run_id),
            )

    def summary(self) -> dict:
        with closing(self._connect()) as connection:
            committed, pending = connection.execute(
                """SELECT
                       COALESCE(SUM(CASE WHEN status = 'settled' THEN actual_usd ELSE 0 END), 0),
                       COALESCE(SUM(CASE WHEN status IN ('reserved', 'uncertain')
                                         THEN reserved_usd ELSE 0 END), 0)
                   FROM vision_budget_requests WHERE run_id = ?""",
                (self.run_id,),
            ).fetchone()
        return {"run_id": self.run_id, "budget_usd": self.budget_usd,
                "settled_usd": float(committed), "reserved_usd": float(pending),
                "remaining_usd": max(0.0, self.budget_usd - float(committed) - float(pending))}

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection


def configured_ledger() -> VisionBudgetLedger:
    path = os.getenv("SCHEMATICAI_RUN_BUDGET_PATH")
    if not path:
        raise ValueError("Paid vision requests need the shared run ledger path.")
    run_id = os.getenv("SCHEMATICAI_RUN_BUDGET_ID", "schematicai-real-data")
    try:
        budget = float(os.getenv("SCHEMATICAI_RUN_BUDGET_USD", "1.75"))
    except ValueError as error:
        raise ValueError("The run budget must be a positive USD amount.") from error
    return VisionBudgetLedger(Path(path), run_id, budget)
