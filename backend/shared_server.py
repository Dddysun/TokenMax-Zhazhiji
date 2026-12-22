"""Opt-in macOS Codex App Server client. Never load, fork or resume a thread."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import time
import sqlite3
import stat

from desktop import DesktopError, DesktopOwnerUnavailable
from platform_support import sqlite_ro_uri
from mission_version import VERSION


def endpoint():
    return Path.home() / ".codex/app-server-control/app-server-control.sock"


def private_socket():
    try:
        path = endpoint()
        folder, sock = path.parent.lstat(), path.lstat()
        # The CLI puts a short Unix socket under a private per-user directory
        # on macOS and symlinks to it from CODEX_HOME (sun_path length limit).
        if stat.S_ISLNK(sock.st_mode):
            target = path.readlink()
            root = Path("/private/tmp") / ("codex-daemon-" + str(os.getuid()))
            if target.parent != root or sock.st_uid != os.getuid():
                return False
            private = root.lstat()
            if not stat.S_ISDIR(private.st_mode) or private.st_uid != os.getuid() or private.st_mode & 0o077:
                return False
            sock = target.lstat()
        return (stat.S_ISDIR(folder.st_mode) and stat.S_ISSOCK(sock.st_mode)
                and folder.st_uid == sock.st_uid == os.getuid()
                and not (folder.st_mode | sock.st_mode) & 0o077)
    except (AttributeError, OSError):
        return False


def owned_threads(workspace):
    path = endpoint().parent.parent / "state_5.sqlite"
    if not workspace or not path.is_file() or path.is_symlink():
        return set()
    with contextlib.closing(sqlite3.connect(sqlite_ro_uri(path), uri=True, timeout=.5)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return {row[0] for row in db.execute(
            "SELECT id FROM threads WHERE archived=0 AND source IN ('vscode','cli') "
            "AND creator_account_id=?", (workspace,))}


class SharedServer:
    def __init__(self):
        self.connection = None
        self.disconnected = True
        self.last_error = None
        self.sequence = 0
        self.policy = {"resume_remaining": 20, "require_service_allowed": True}
        self.lock = asyncio.Lock()
        self.owners = {}
        self.workspace = self.login = None

    async def start(self):
        if not private_socket():
            raise DesktopError("private Codex endpoint unavailable")
        from websockets.asyncio.client import unix_connect
        self.connection = await unix_connect(str(endpoint()), uri="ws://localhost/rpc",
            proxy=None, open_timeout=3, close_timeout=1, max_size=8*1024*1024, compression=None)
        self.disconnected = False
        result = await self.call("initialize", {"clientInfo": {"name": "tokenmax", "version": VERSION},
                                              "capabilities": {"experimentalApi": True}})
        if not result.get("codexHome") or Path(result["codexHome"]).resolve() != endpoint().parent.parent.resolve():
            raise DesktopError("different Codex home")
        await self.connection.send(json.dumps({"method": "initialized"}))

    async def close(self):
        self.disconnected = True
        self.owners.clear()
        self.workspace = self.login = None
        if self.connection:
            with contextlib.suppress(Exception):
                await self.connection.close()
        self.connection = None

    async def call(self, method, params):
        async with self.lock:
            if self.disconnected:
                raise DesktopError("shared server disconnected")
            self.sequence += 1
            try:
                async with asyncio.timeout(6):
                    await self.connection.send(json.dumps({"id": self.sequence, "method": method, "params": params}))
                    while True:
                        value = json.loads(await self.connection.recv())
                        if "method" in value:
                            # No approval or tool requests are handled on this channel.
                            if "id" in value or value["method"] == "account/updated":
                                raise ConnectionError()
                            continue
                        if value.get("id") != self.sequence:
                            raise ConnectionError()
                        if "error" in value:
                            raise DesktopError("shared request rejected: " + method)
                        if not isinstance(value.get("result"), dict):
                            raise ConnectionError()
                        return value["result"]
            except DesktopError:
                raise
            except Exception:
                self.last_error = "shared protocol unavailable"
                await self.close()
                raise DesktopError(self.last_error) from None

    def matches(self, workspace, login):
        return bool(workspace and login and workspace == self.workspace and login == self.login)

    async def verify(self, workspace, login):
        if not workspace or not login:
            raise DesktopError("missing account")
        account = (await self.call("account/read", {"refreshToken": False})).get("account") or {}
        limits = await self.call("account/rateLimits/read", {})
        if (account.get("type") != "chatgpt" or account.get("email") != login
                or limits.get("accountId") != workspace):
            await self.close()
            raise DesktopError("different account")
        return limits

    async def discover(self, workspace, login):
        self.owners.clear()
        await self.verify(workspace, login)
        cursor, seen = None, set()
        for _ in range(25):
            page = await self.call("thread/loaded/list", {"cursor": cursor, "limit": 100})
            if not isinstance(page["data"], list) or not all(isinstance(x,str) for x in page["data"]):
                raise DesktopError("unknown thread list")
            seen.update(page["data"])
            cursor = page.get("nextCursor")
            if not cursor:
                break
        self.workspace, self.login = workspace, login
        self.owners = dict.fromkeys(seen & owned_threads(workspace), "local")
        return sorted(self.owners)

    async def snapshot(self, tid, host="local"):
        if host != "local" or tid not in self.owners:
            raise DesktopOwnerUnavailable("no shared owner")
        thread = (await self.call("thread/read", {"threadId": tid, "includeTurns": False}))["thread"]
        status = thread["status"]
        if (thread.get("id") != tid or thread.get("canAcceptDirectInput") is not True
                or (status.get("type") == "active" and not isinstance(status.get("activeFlags"), list))
                or status.get("type") not in ("active", "idle", "systemError")):
            raise DesktopOwnerUnavailable("direct input unavailable")
        raw = (await self.call("thread/turns/list", {"threadId": tid, "limit": 2,
                        "itemsView": "notLoaded", "sortDirection": "desc"}))["data"]
        if not isinstance(raw, list) or not raw:
            raise DesktopOwnerUnavailable("no confirmed turn")
        turns = []
        for row in raw:
            info = (row.get("error") or {}).get("codexErrorInfo")
            if (not row.get("id") or type(row.get("startedAt")) is not int or row["startedAt"] <= 0
                    or row.get("status") not in ("inProgress", "interrupted", "completed", "failed")):
                raise DesktopError("unknown turn")
            turns.append({"id": row["id"], "status": row["status"],
                "started_at_ms": (row.get("startedAt") or 0) * 1000,
                "client_message_id": row.get("clientTurnId"),
                "quota_error": "usageLimitExceeded" if info == "usageLimitExceeded" else None})
        active = [t for t in turns if t["status"] == "inProgress"]
        if (len(active) > 1 or bool(active) != (status["type"] == "active")
                or active and active[0] != turns[0]):
            raise DesktopError("inconsistent active turn")
        goal = (await self.call("thread/goal/get", {"threadId": tid}))["goal"]
        queue = await self.call("thread/queue/list", {"threadId": tid, "limit": 1})
        if queue.get("data") != [] or queue.get("nextCursor") or goal is not None:
            status = dict(status, activeFlags=["waitingOnUserInput"])
        return {"thread": {"id": tid, "name": thread.get("name") or tid, "cwd": thread.get("cwd"),
                           "updatedAt": thread.get("updatedAt"), "status": status,
                           "execution_stage": {"turn_id": turns[0]["id"], "phase":"waiting"}},
                "turns": turns, "goal": goal}

    async def check_write(self, tid, expected, interrupt):
        limits = await self.verify(self.workspace, self.login)
        if not interrupt:
            from quota import parse_bucket, quota_usable
            sample = parse_bucket(limits, "codex", time.time(), stale_grace=0)
            if not quota_usable(sample, self.policy):
                raise DesktopError("shared quota changed")
        if not expected or tid not in owned_threads(self.workspace):
            raise DesktopError("unverified conversation")
        view = await self.snapshot(tid)
        latest, status = view["turns"][0], view["thread"]["status"]
        if (latest["id"] != expected or (latest["status"] == "inProgress") != interrupt
                or status.get("activeFlags") or view["goal"] is not None):
            raise DesktopError("shared conversation changed")

    async def interrupt(self, tid, turn_id, host="local"):
        if host != "local":
            raise DesktopError("local only")
        await self.check_write(tid, turn_id, True)
        await self.call("turn/interrupt", {"threadId": tid, "turnId": turn_id})
        # Guardian separately verifies the same interrupted turn before saving.
        return {"ok": True, "interruptedTurnId": turn_id}

    async def dispatch(self, tid, request, prior):
        if request.get("threadId") != tid or not request.get("clientUserMessageId"):
            raise DesktopError("invalid shared dispatch")
        await self.check_write(tid, prior, False)
        # Never retry a write on ambiguous timeout or malformed acknowledgement.
        response = await self.call("turn/start", {k: request[k] for k in ("threadId", "clientUserMessageId", "input")})
        turn = response.get("turn") or {}
        if (not turn.get("id") or turn["id"] == prior or turn.get("status") not in ("inProgress","completed")
                or turn.get("clientTurnId") not in (None, request["clientUserMessageId"])):
            raise DesktopError("unverified shared dispatch")
        return {"turn": {"id": turn["id"], "status": turn["status"]}}
