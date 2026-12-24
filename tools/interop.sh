#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
if [ -z "${DUPLEX_INTEROP_BUS:-}" ]; then
    DUPLEX_INTEROP_BUS=1 exec dbus-run-session -- "$0" "$@"
fi

# Compile first: the pairing window is only 2 minutes.
(cd "$root/android" && ./gradlew --quiet :app:compileDebugUnitTestKotlin)

work=$(mktemp -d)
cli() { XDG_DATA_HOME="$work/data" PYTHONPATH="$root/desktop" "$root/.venv/bin/python" -u -m duplex_service "$@"; }
trap '[ -f "$work/serve.log" ] && tail -40 "$work/serve.log" >&2; kill "${idle:-}" "${server:-}" "${pairing:-}" "${approver:-}" 2>/dev/null || true; exec 3>&-; rm -rf "$work"' EXIT
wait_for() {
    for _ in $(seq 100); do
        if eval "$1"; then return 0; fi
        sleep 0.1
    done
    echo "tempo esgotado: $1" >&2
    cat "$work"/*.log >&2
    exit 1
}

"$root/.venv/bin/python" "$root/tools/idle_desktop.py" &
idle=$!
wait_for "gdbus call --session -d org.gnome.ScreenSaver -o /org/gnome/ScreenSaver -m org.gnome.ScreenSaver.GetActive >/dev/null 2>&1"

cli serve --host 127.0.0.1 --port 0 --name Interop >"$work/serve.log" 2>&1 &
server=$!
wait_for "cli status >/dev/null 2>&1"
mkdir "$work/downloads"
gdbus call --session -d io.github.shovelcheco2.Duplex.Service -o /io/github/shovelcheco2/Duplex/Service \
    -m io.github.shovelcheco2.Duplex1.SetDownloadDir "$work/downloads" >/dev/null
gdbus call --session -d io.github.shovelcheco2.Duplex.Service -o /io/github/shovelcheco2/Duplex/Service \
    -m io.github.shovelcheco2.Duplex1.SetPicturesDir "$work/downloads" >/dev/null
gdbus call --session -d io.github.shovelcheco2.Duplex.Service -o /io/github/shovelcheco2/Duplex/Service \
    -m io.github.shovelcheco2.Duplex1.SetAutoAccept false >/dev/null

mkfifo "$work/answers"
cli pair <"$work/answers" >"$work/pair.log" 2>&1 &
pairing=$!
exec 3>"$work/answers"
wait_for "uri=\$(grep -ao 'duplex://pair[^ ]*' \"\$work/pair.log\")"

# Approve the single pairing request the test makes once it has the right pin.
( wait_for "grep -q 'Aceitar o dispositivo' \"\$work/pair.log\"" && echo s >&3 ) &
approver=$!

cd "$root/android"
DUPLEX_PAIR_URI="$uri" DUPLEX_ROOT="$root" DUPLEX_DATA="$work/data" DUPLEX_DOWNLOADS="$work/downloads" ./gradlew --quiet :app:testDebugUnitTest --tests '*InteropTest' --rerun
cat "$work/serve.log"
