from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .db import RuntimeDatabase, SchemaVersionError


@dataclass(frozen=True)
class RecoveryReport:
    state: str
    reason_code: str | None
    detail: str
    pending_requests: tuple[str, ...] = ()

    @property
    def writable(self) -> bool:
        return self.state == "healthy"


def recover_runtime(database_path: Path | str) -> tuple[RuntimeDatabase | None, RecoveryReport]:
    db = RuntimeDatabase(database_path)
    try:
        db.open()
        db.migrate()
        ok, detail = db.integrity_check()
        if not ok:
            db.close()
            return None, RecoveryReport("degraded", "database-integrity", detail)
        db.verify_schema()
        pending = tuple(
            row[0] for row in db.conn.execute("SELECT request_id FROM requests WHERE status='pending' ORDER BY created_at")
        )
        if pending:
            db.record_health("degraded", "pending-requests", f"{len(pending)} request(s) require reconciliation")
            return db, RecoveryReport(
                "degraded", "pending-requests", "manual or operation-specific replay required", pending
            )
        db.record_health("healthy", detail="runtime recovery completed")
        return db, RecoveryReport("healthy", None, "runtime recovery completed")
    except SchemaVersionError as exc:
        db.close()
        return None, RecoveryReport("degraded", "schema-incompatible", str(exc))
    except (sqlite3.DatabaseError, OSError, RuntimeError) as exc:
        db.close()
        return None, RecoveryReport("degraded", "recovery-failed", str(exc))
    except Exception as exc:
        db.close()
        return None, RecoveryReport("degraded", "recovery-failed", str(exc))
