#!/usr/bin/env bash
set -euo pipefail

app_id=io.github.shovelcheco2.Duplex
repo=https://github.com/shovelcheco2/duplex
prefix=${XDG_DATA_HOME:-$HOME/.local/share}
lib=$HOME/.local/lib/duplex
bin=$HOME/.local/bin
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user

have_user_systemd() { systemctl --user show-environment >/dev/null 2>&1; }

remove() {
    if have_user_systemd; then
        systemctl --user disable --now duplex.service 2>/dev/null || true
    fi
    rm -rf "$lib"
    rm -f "$bin/duplex" "$bin/duplex-service" \
        "$units/duplex.service" \
        "$prefix/dbus-1/services/$app_id.Service.service" \
        "$prefix/applications/$app_id.desktop" \
        "$prefix/icons/hicolor/scalable/apps/$app_id.svg"
    if have_user_systemd; then systemctl --user daemon-reload; fi
    echo "Duplex removido. Pareamentos e histórico continuam em $prefix/duplex; apague a pasta se quiser."
}

if [ "${1:-}" = "--remover" ]; then
    remove
    exit 0
fi

python3 -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")' 2>/dev/null || {
    echo "Faltam GTK 4 e libadwaita para Python. No Ubuntu: sudo apt install python3-gi gir1.2-adw-1" >&2
    exit 1
}
python3 -c 'import venv, ensurepip' 2>/dev/null || {
    echo "Falta o módulo venv do Python. No Ubuntu: sudo apt install python3-venv" >&2
    exit 1
}

source_dir=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)
if [ ! -d "$source_dir/desktop/duplex_service" ]; then
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    echo "Baixando o Duplex..."
    curl -fsSL "$repo/archive/refs/heads/main.tar.gz" | tar -xz -C "$work" --strip-components=1
    source_dir=$work
fi

echo "Instalando em $lib..."
rm -rf "$lib"
mkdir -p "$lib" "$bin" "$units" "$prefix/dbus-1/services" "$prefix/applications" "$prefix/icons/hicolor/scalable/apps"
cp -r "$source_dir/desktop/duplex_service" "$source_dir/desktop/duplex_ui" "$lib/"
find "$lib" -name __pycache__ -prune -exec rm -rf {} +
# System site packages give the venv PyGObject and GTK; pip adds what Ubuntu does not ship by default.
python3 -m venv --system-site-packages "$lib/venv"
"$lib/venv/bin/pip" install --quiet --disable-pip-version-check "aiohttp>=3.9" "cryptography>=41" "qrcode>=7"

for name in duplex:duplex_ui duplex-service:duplex_service; do
    cat >"$bin/${name%%:*}" <<EOF
#!/bin/sh
PYTHONPATH="$lib" exec "$lib/venv/bin/python" -m ${name##*:} "\$@"
EOF
    chmod 755 "$bin/${name%%:*}"
done

sed "s#@BINDIR@#$bin#" "$source_dir/packaging/duplex.service" >"$units/duplex.service"
sed "s#@BINDIR@#$bin#" "$source_dir/packaging/$app_id.Service.service" >"$prefix/dbus-1/services/$app_id.Service.service"
sed "s#@BINDIR@#$bin#" "$source_dir/packaging/$app_id.desktop" >"$prefix/applications/$app_id.desktop"
cp "$source_dir/packaging/$app_id.svg" "$prefix/icons/hicolor/scalable/apps/"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$prefix/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$prefix/icons/hicolor" 2>/dev/null || true

if have_user_systemd; then
    systemctl --user daemon-reload
    systemctl --user enable --now duplex.service
    echo "Serviço iniciado e ativado no login (systemctl --user status duplex)."
else
    echo "Sem systemd de usuário: inicie o serviço com duplex-service serve."
fi
echo "Pronto. Abra o Duplex pelo menu de aplicativos."
case ":$PATH:" in *":$bin:"*) ;; *) echo "Obs.: $bin não está no PATH." ;; esac
