#!/bin/zsh
# Opt-in only. No global environment, launch agent, bootstrap or remote control.
set -euo pipefail
desktop="/Applications/ChatGPT.app"
manager="/Applications/TokenMax.app"
cli="$desktop/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
runtime="$manager/Contents/Resources/python/bin/python3"
running_count=$(/usr/bin/osascript -l JavaScript -e '
ObjC.import("AppKit")
$.NSRunningApplication.runningApplicationsWithBundleIdentifier("com.openai.codex").count +
$.NSRunningApplication.runningApplicationsWithBundleIdentifier("com.dddysun.CodexMissionManager").count')
if [[ "$running_count" != 0 ]]; then
    echo "请先保存工作并退出 ChatGPT 和 TokenMax。已保留正在运行的应用。"
    exit 1
fi
if [[ ! -x "$cli" || ! -x "$runtime" ]]; then
    echo "请先将 ChatGPT 和 TokenMax 安装到「应用程序」。"
    exit 1
fi
if [[ -n "${CODEX_HOME:-}" && "$CODEX_HOME" != "$HOME/.codex" ]]; then
    echo "共享模式仅支持默认 Codex 目录。"
    exit 1
fi
cd "$HOME"
ready() {
    "$cli" app-server daemon version 2>/dev/null | "$runtime" -B -I -c '
import json, sys
try:
    d=json.load(sys.stdin)
    ok=d.get("status")=="running" and d.get("cliVersion") and d["cliVersion"]==d.get("appServerVersion")
except ValueError:
    ok=False
raise SystemExit(0 if ok else 1)'
}
server=""
if ! ready; then
    if [[ -S "$HOME/.codex/app-server-control/app-server-control.sock" ]]; then
        echo "已有服务未通过版本核对，保留原进程。"
        exit 1
    fi
    "$cli" app-server --listen unix:// </dev/null >/dev/null 2>&1 &
    server=$!
    for attempt in {1..20}; do
        kill -0 "$server" 2>/dev/null || break
        if ready; then break; fi
        /bin/sleep 0.3
    done
    if ! ready; then
        kill -TERM "$server" 2>/dev/null || true
        echo "共享服务未就绪。"
        exit 1
    fi
fi
/usr/bin/open --env CODEX_APP_SERVER_USE_LOCAL_DAEMON=1 -a "$desktop"
/usr/bin/open --env TOKENMAX_SHARED_CODEX=1 -a "$manager"
if [[ -n "$server" ]]; then
    echo "共享模式运行中。任务结束并退出两个应用后再按 Control-C。"
    trap 'kill -TERM "$server" 2>/dev/null || true' INT TERM HUP
    wait "$server"
fi
