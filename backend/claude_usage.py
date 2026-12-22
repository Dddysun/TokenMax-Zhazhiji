"""Display-only Claude signals. No network, sign-in, or automation authority."""
import json
import os
from pathlib import Path
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from platform_support import support_directory, private_directory
from quota import finite_number

LIMIT = 1024 * 1024
FRESH_SECONDS = 600
WINDOWS = (("five_hour", "fh", 300), ("seven_day", "sd", 10080))


def desktop_history():
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
    else:
        root = Path.home() / ".config"
    return root / "Claude/plan-usage-history.json"


def read_json(path):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(LIMIT + 1)
        data = json.loads(raw) if len(raw) <= LIMIT else None
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def windows(raw, *, history=False):
    result = []
    if not isinstance(raw, dict):
        return result
    for key, short, duration in WINDOWS:
        raw_window = raw.get(short if history else key)
        if not history and not isinstance(raw_window, dict):
            continue
        used = raw_window if history else raw_window.get("used_percentage")
        reset = None if history else raw_window.get("resets_at")
        if not finite_number(used) or not 0 <= used <= 100:
            continue
        if not history and (not finite_number(reset) or not 0 < reset < 1e11):
            continue
        result.append({"id": key, "kind": "weekly" if duration == 10080 else key,
                       "minutes": duration, "remaining": round(100 - used, 4), "reset": reset})
    return result


def snapshot(history_path=None, status_path=None, now=None):
    now = time.time() if now is None else now
    history = read_json(history_path or desktop_history()) or {}
    line = read_json(status_path or support_directory() / "claude-windows.json") or {}
    candidates = []
    if history.get("version") == 2 and isinstance(history.get("samples"), list) and history["samples"]:
        sample = history["samples"][-1]
        # Desktop history doesn't identify the current login or provide reset
        # dates. Don't concatenate accounts or backfill missing windows.
        if isinstance(sample, dict) and type(sample.get("t")) is int and 0 < sample["t"] <= now * 1000:
            candidates.append((sample["t"]/1000, "desktop_history", windows(sample.get("u"), history=True)))
    stamp = line.get("observed_at")
    if finite_number(stamp) and 0 < stamp <= now:
        candidates.append((stamp, "statusline", [w for w in windows(line.get("rate_limits")) if w["reset"] > now]))
    if not candidates:
        return None
    stamp, source, values = max(candidates, key=lambda row: row[0])
    if not values:
        return None
    return {"source": source, "observed_at": stamp, "stale": now - stamp > FRESH_SECONDS,
            "quota_windows": values, "can_control": False}


def capture(stream, directory=None):
    """Optional Claude Code statusLine pipe. Never persist its raw JSON."""
    import tempfile
    raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        return
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return
    if not isinstance(value, dict):
        return
    clean = {w["id"]: {"used_percentage": round(100 - w["remaining"], 4), "resets_at": w["reset"]}
             for w in windows(value.get("rate_limits"))}
    root = private_directory(directory or support_directory())
    with tempfile.NamedTemporaryFile(dir=root, delete=False, mode="w") as out:
        json.dump({"observed_at": time.time(), "rate_limits": clean}, out)
    os.replace(out.name, root / "claude-windows.json")


if __name__ == "__main__":
    capture(sys.stdin.buffer)
