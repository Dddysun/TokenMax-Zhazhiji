"""Metadata-only directory of local Codex chats."""
from pathlib import Path
import sqlite3
import time
from stages import from_history
from paginated import project
from platform_support import sqlite_ro_uri


def chat_key(kind, host, thread_id):
    return "%s:%s:%s" % (kind, host, thread_id)


def entry(thread_id, title, kind="codex", host="local", status="notLoaded", updated_at=None):
    local = kind == "codex" and host == "local"
    return {"key": chat_key(kind, host, thread_id), "id": thread_id, "name": title or thread_id,
            "kind": kind, "host_id": host, "category": "codex" if local else "unsupported",
            "status": status, "updated_at": updated_at, "can_control": local,
            "capability_note": None if local else "本次仅显示目录，未启用自动执行",
            "source_label": "Codex · 本机" if local else "Codex"}


async def refresh_catalog(rpc, store, config, scope):
    now = time.time()
    account_id = ((store.get("account_display") or {}).get("account") or {}).get("id")
    items, error = {}, None
    path = Path(config.get("desktop_database", str(Path.home() / ".codex/state_5.sqlite")))
    local_ids = set()
    try:
        db = sqlite3.connect(sqlite_ro_uri(path), uri=True, timeout=1)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            mode = "history_mode" if "history_mode" in columns else "NULL"
            paged = set()
            for tid, title, updated, owner, rollout, history_mode in db.execute(
                    "SELECT id,coalesce(nullif(name,''),title),updated_at,creator_account_id,rollout_path," + mode +
                    " FROM threads WHERE archived=0 AND source IN ('vscode','cli') ORDER BY updated_at DESC"):
                if (owner and owner != account_id) or (history_mode == "paginated" and not owner):
                    continue
                row = entry(tid, title, updated_at=updated)
                if history_mode == "paginated":
                    paged.add(tid)
                    row.update(status="unknown", execution_stage=None)
                else:
                    row["execution_stage"] = from_history(rollout, tid, config.get("desktop_sessions_dir"))
                local_ids.add(tid)
                row["status_observed_at"] = now
                items[row["key"]] = row
        finally:
            db.close()
        for tid, view in project(path.parent, paged, now, config.get("max_sample_age_seconds", 90)).items():
            items[chat_key("codex", "local", tid)].update(view)
    except sqlite3.Error as exc:
        error = type(exc).__name__
    # A metadata read never opens a dormant conversation or starts inference.
    for tid in getattr(rpc, "available", []):
        if getattr(rpc, 'hosts', {}).get(tid, 'local') != 'local':
            continue
        if not error and tid not in local_ids:
            continue
        key = chat_key("codex", "local", tid)
        try:
            view = (await rpc.call("thread/read", {"threadId": tid}))["thread"]
            row = items.get(key) or entry(tid, view.get("name"))
            row.update(status=view["status"]["type"], runtime=view["status"], status_observed_at=now)
            live, saved = view.get("execution_stage"), row.get("execution_stage")
            if live:
                # A new turn with no public message must not inherit an old result.
                row["execution_stage"] = (saved if saved and saved.get("turn_id") == live.get("turn_id")
                    and live.get("phase") == "waiting" else live)
            items[key] = row
        except Exception:
            if key in items:
                items[key].update(status="unknown", runtime={"type": "unknown"}, status_observed_at=now)
                if getattr(rpc, 'shared', False):
                    items[key]["can_control"] = False
    result = {"scope": scope, "account_id": account_id, "observed_at": now,
              "items": sorted(items.values(), key=lambda x: x.get("updated_at") or 0, reverse=True),
              "local_error": error, "local_only": True}
    for row in result['items']:
        if config.get('control_available') is False or (
                getattr(rpc, 'shared', None) and row['id'] not in rpc.available):
            row['can_control'] = False
            row['capability_note'] = '仅监测'
    store.put("chat_catalog", result)
    return result
