#!/usr/bin/env bash
set -euo pipefail

app_id=io.github.shovelcheco2.Duplex
repo=https://github.com/shovelcheco2/duplex
prefix=${XDG_DATA_HOME:-$HOME/.local/share}
lib=$HOME/.local/lib/duplex
bin=$HOME/.local/bin
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
extension_uuid=duplex@shovelcheco2.github.io
extension_dir=$prefix/gnome-shell/extensions/$extension_uuid
nautilus_extension=$prefix/nautilus-python/extensions/duplex_nautilus.py
nautilus_script="$prefix/nautilus/scripts/Enviar com Duplex"

set_extension_enabled() {
    command -v gsettings >/dev/null || return 0
    local list
    list=$(/usr/bin/python3 - "$1" "$extension_uuid" "$(gsettings get org.gnome.shell enabled-extensions)" <<'PY'
import ast, sys
mode, uuid, cur = sys.argv[1], sys.argv[2], sys.argv[3].removeprefix("@as ")
print([u for u in ast.literal_eval(cur) if u != uuid] + ([uuid] if mode == "on" else []))
PY
)
    gsettings set org.gnome.shell enabled-extensions "$list"
}

have_user_systemd() { systemctl --user show-environment >/dev/null 2>&1; }

remove() {
    if have_user_systemd; then
        systemctl --user disable --now duplex.service 2>/dev/null || true
    fi
    gnome-extensions disable "$extension_uuid" 2>/dev/null || true
    set_extension_enabled off
    rm -rf "$lib" "$extension_dir"
    rm -f "$nautilus_extension" "$nautilus_script"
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

/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")' 2>/dev/null || {
    echo "Faltam GTK 4 e libadwaita para Python. No Ubuntu: sudo apt install python3-gi gir1.2-adw-1" >&2
    exit 1
}
/usr/bin/python3 -c 'import venv, ensurepip' 2>/dev/null || {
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
/usr/bin/python3 -m venv --system-site-packages "$lib/venv"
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
# The Shell extension is what lets copy and paste cross between the computer and the phone.
extension_changed=
cmp -s "$source_dir/gnome-extension/extension.js" "$extension_dir/extension.js" || extension_changed=1
mkdir -p "$extension_dir"
cp "$source_dir/gnome-extension/metadata.json" "$source_dir/gnome-extension/extension.js" "$extension_dir/"
if gnome-extensions enable "$extension_uuid" 2>/dev/null; then
    extension_note="Área de transferência comum ativa."
    # The Shell keeps running the code it loaded at login.
    if [ -n "$extension_changed" ]; then
        extension_note="A área de transferência comum mudou: saia da sessão e entre de novo para usar a versão nova."
    fi
else
    set_extension_enabled on
    extension_note="A área de transferência comum começa a funcionar no próximo login."
fi
# The menu item needs nautilus-python; without it, the same action lives under Scripts.
# The extension goes in anyway, so installing the package later is enough to get the menu item.
install -Dm644 "$source_dir/nautilus/duplex_nautilus.py" "$nautilus_extension"
if ls /usr/lib/*/nautilus/extensions-4/libnautilus-python.so >/dev/null 2>&1; then
    rm -f "$nautilus_script"
    nautilus_note=""
else
    install -Dm755 "$source_dir/nautilus/enviar-com-duplex.sh" "$nautilus_script"
    nautilus_note="Arquivos: clique direito → Scripts → Enviar com Duplex. Para o item direto no menu: Duplex → Preferências → Enviar para no clique direito."
fi
command -v update-desktop-database >/dev/null && update-desktop-database -q "$prefix/applications" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$prefix/icons/hicolor" 2>/dev/null || true

if have_user_systemd; then
    systemctl --user daemon-reload
    systemctl --user enable duplex.service
    systemctl --user restart duplex.service
    echo "Serviço iniciado e ativado no login (systemctl --user status duplex)."
else
    echo "Sem systemd de usuário: inicie o serviço com duplex-service serve."
fi
echo "$extension_note"
[ -z "$nautilus_note" ] || echo "$nautilus_note"
echo "Pronto. Abra o Duplex pelo menu de aplicativos."
case ":$PATH:" in *":$bin:"*) ;; *) echo "Obs.: $bin não está no PATH." ;; esac
