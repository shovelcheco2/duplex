#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
if [ -z "${DUPLEX_INTEROP_BUS:-}" ]; then
    DUPLEX_INTEROP_BUS=1 exec dbus-run-session -- "$0" "$@"
fi

work=$(mktemp -d)
cli() { XDG_DATA_HOME="$work/data" PYTHONPATH="$root/desktop" "$root/.venv/bin/python" -u -m duplex_service "$@"; }
trap 'kill "$server" "$pairing" 2>/dev/null || true; exec 3>&-; rm -rf "$work"' EXIT

cli serve --host 127.0.0.1 --port 0 --name Interop >"$work/serve.log" 2>&1 &
server=$!
until cli status >/dev/null 2>&1; do sleep 0.1; done

mkfifo "$work/answers"
cli pair <"$work/answers" >"$work/pair.log" 2>&1 &
pairing=$!
exec 3>"$work/answers"
until uri=$(grep -ao 'duplex://pair[^ ]*' "$work/pair.log"); do sleep 0.1; done

# Approve the single pairing request the test makes once it has the right pin.
( until grep -q 'Aceitar o dispositivo' "$work/pair.log"; do sleep 0.1; done; echo s >&3 ) &

cd "$root/android"
DUPLEX_PAIR_URI="$uri" ./gradlew --quiet :app:testDebugUnitTest --tests '*InteropTest' --rerun
cat "$work/serve.log"
