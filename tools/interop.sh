#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'kill "$server" 2>/dev/null || true; exec 3>&-; rm -rf "$work"' EXIT

mkfifo "$work/stdin"
XDG_DATA_HOME="$work/data" PYTHONPATH="$root/desktop" \
    "$root/.venv/bin/python" -u -m duplex_service serve --host 127.0.0.1 --port 0 --pair --name "Interop" \
    <"$work/stdin" >"$work/log" 2>&1 &
server=$!
exec 3>"$work/stdin"

for _ in $(seq 50); do
    uri=$(grep -ao 'duplex://pair[^ ]*' "$work/log" || true)
    [ -n "$uri" ] && break
    sleep 0.1
done
[ -n "$uri" ] || { cat "$work/log"; exit 1; }

# Approve the single pairing request the test makes once it has the right pin.
( until grep -q 'Aceitar o dispositivo' "$work/log"; do sleep 0.1; done; echo s >&3 ) &

cd "$root/android"
DUPLEX_PAIR_URI="$uri" ./gradlew --quiet :app:testDebugUnitTest --tests '*InteropTest' --rerun
grep -av '[█▀▄]' "$work/log" | sed -E 's/s=[^&]+/s=<oculto>/'
