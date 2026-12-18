#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=${1:-$(mktemp -d)}
if [ -z "${DUPLEX_BROADWAY_BUS:-}" ]; then
    DUPLEX_BROADWAY_BUS=1 exec dbus-run-session -- "$0" "$work"
fi

mkdir -p "$work/downloads"
export XDG_DATA_HOME="$work/data" PYTHONPATH="$root/desktop"
cli() { "$root/.venv/bin/python" -m duplex_service "$@"; }

gtk4-broadwayd :5 >"$work/broadwayd.log" 2>&1 &
cli serve --host 127.0.0.1 --port 0 --name Notebook >"$work/serve.log" 2>&1 &
until cli status >/dev/null 2>&1; do sleep 0.1; done
gdbus call --session -d io.github.shovelcheco2.Duplex.Service -o /io/github/shovelcheco2/Duplex/Service \
    -m io.github.shovelcheco2.Duplex1.SetDownloadDir "$work/downloads" >/dev/null
echo "$DBUS_SESSION_BUS_ADDRESS" >"$work/bus"
echo "UI em http://127.0.0.1:8085/ (dados em $work). Ctrl+C para sair."
GDK_BACKEND=broadway BROADWAY_DISPLAY=:5 "$root/.venv/bin/python" -m duplex_ui
