"""Read-only Codex history projection. This module never authorizes a send."""
import json
import sqlite3
from pathlib import Path

from platform_support import sqlite_ro_uri
from stages import public_item


def latest(db, tid, now, max_age):
    row = db.execute(
        "SELECT turn_id,status,started_at FROM thread_turns WHERE thread_id=? "
        "ORDER BY rollout_ordinal DESC LIMIT 1", (tid,)).fetchone()
    if not row:
        return None
    turn, status, started = row
    last = db.execute(
        "SELECT created_at_ms FROM thread_items WHERE thread_id=? AND turn_id=? "
        "ORDER BY rollout_ordinal DESC LIMIT 1", (tid, turn)).fetchone()
    activity = max(started or 0, (last[0] or 0) / 1000 if last else 0)
    # Crashed writers can leave old inProgress records. Never infer approval,
    # controllability, or a fresh heartbeat simply because the DB was read.
    runtime = {"completed": "idle", "failed": "systemError", "interrupted": "interrupted"}.get(status, "unknown")
    if status == "inProgress" and 0 <= now - activity <= max_age:
        runtime = "active"
    stage = dict(source="paginated", turn_id=turn, turn_status=status,
                 phase="waiting", text=None, updated_at=None)
    item = db.execute(
        "SELECT CASE WHEN length(item_json)<=262144 THEN item_json END,created_at_ms "
        "FROM thread_items WHERE thread_id=? AND turn_id=? AND item_type='agentMessage' "
        "ORDER BY rollout_ordinal DESC LIMIT 1", (tid, turn)).fetchone()
    if item and item[0]:
        try:
            data = json.loads(item[0])
            public = public_item(data)
            if public and not data.get("moderation"):
                stage.update(public, updated_at=item[1] / 1000 if item[1] else None)
        except (TypeError, ValueError, RecursionError):
            pass
    return {"status": runtime, "runtime": {"type": runtime, "source": "history"},
            "execution_stage": stage, "status_observed_at": activity if runtime == "active" else now}


def project(directory, ids, now, max_age):
    if not ids:
        return {}
    path = Path(directory) / "thread_history_1.sqlite"
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        db = sqlite3.connect(sqlite_ro_uri(path), uri=True, timeout=.5)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            result = {}
            for tid in ids:
                try:
                    view = latest(db, tid, now, max_age)
                    if view:
                        result[tid] = view
                except (TypeError, ValueError, OverflowError):
                    continue
            return result
        finally:
            db.close()
    except sqlite3.Error:
        return {}
