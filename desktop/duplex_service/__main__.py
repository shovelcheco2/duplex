import argparse
import asyncio
import logging
import os
import signal
import socket
import sys
from pathlib import Path

from gi.events import GLibEventLoop
from gi.repository import Gio, GLib

from . import client, discovery, ipc, notify, presence, protocol
from .pairing import parse_uri
from .service import DEFAULT_PORT, Service


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "duplex"


def glib_runner() -> asyncio.Runner:
    return asyncio.Runner(loop_factory=lambda: GLibEventLoop(GLib.MainContext.default()))


async def _serve(args) -> None:
    service = Service(data_dir(), args.name or socket.gethostname(), args.host, args.port)
    await service.start()
    try:
        exported = await ipc.export(service)
    except ipc.IpcError as e:
        await service.stop()
        sys.exit(str(e))
    notifier = notify.Notifier(service.hub, exported.connection)
    watcher = presence.PresenceWatcher(service.hub, exported.connection)
    announcer = discovery.Announcer(service)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    print("Duplex rodando. Ctrl+C para sair.", flush=True)
    try:
        await stop.wait()
    finally:
        announcer.close()
        watcher.close()
        notifier.close()
        exported.close()
        await service.stop()


def _bus() -> Gio.DBusProxy:
    try:
        proxy = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None,
            ipc.BUS_NAME, ipc.OBJECT_PATH, ipc.INTERFACE, None,
        )
    except GLib.Error as e:
        sys.exit(f"Erro: sem barramento de sessão ({e.message})")
    if proxy.get_name_owner() is None:
        sys.exit("O serviço do Duplex não está rodando. Inicie com: duplex_service serve")
    return proxy


def _call(proxy: Gio.DBusProxy, method: str, signature: str | None = None, *args, timeout: int = 30_000):
    params = GLib.Variant(f"({signature})", args) if signature else None
    try:
        result = proxy.call_sync(method, params, Gio.DBusCallFlags.NONE, timeout, None)
    except GLib.Error as e:
        remote = Gio.DBusError.get_remote_error(e)
        message = e.message.removeprefix(f"GDBus.Error:{remote}: ") if remote else e.message
        sys.exit(f"Erro: {message}")
    return result.unpack() if result is not None else ()


def _status(_args) -> None:
    proxy = _bus()
    (state,) = _call(proxy, "GetState")
    if state.get("paused"):
        print(f"{state['name']}: pausado")
    elif state.get("listening"):
        print(f"{state['name']}: ouvindo em {state['host']}:{state['port']}")
    else:
        print(f"{state['name']}: sem rede local")
    print(f"Downloads: {state['download_dir']}")
    (devices,) = _call(proxy, "ListDevices")
    if not devices:
        print("Nenhum dispositivo pareado.")
    for d in devices:
        presence = "conectado" if d["connected"] else f"visto {d.get('last_seen', 'nunca')}"
        battery = f", bateria {d['battery']}%" if "battery" in d else ""
        print(f"{d['id']}  {d['name']}  {presence}{battery}")


def _pair(_args) -> None:
    import qrcode

    proxy = _bus()
    (uri,) = _call(proxy, "StartPairing")
    qr = qrcode.QRCode(border=2)
    qr.add_data(uri)
    qr.print_ascii(invert=True)
    print(f"Escaneie no celular em até 2 minutos, ou cole o código:\n{uri}", flush=True)

    loop = GLib.MainLoop()
    outcome = {"done": False}

    def on_signal(_proxy, _sender, name, params):
        values = params.unpack()
        if name == "PairingRequested":
            request_id, device, address = values
            answer = input(f"\nAceitar o dispositivo {device!r} ({address})? [s/N] ").strip().lower()
            _call(proxy, "AnswerPairing", "sb", request_id, answer in ("s", "sim"))
        elif name == "PairingFinished":
            outcome["done"] = True
            print("Pareado." if values[1] else "Pareamento recusado.")
            loop.quit()

    def check_window():
        (state,) = _call(proxy, "GetState")
        if state.get("pairing_remaining", 0) == 0 and not outcome["done"]:
            print("A janela de pareamento fechou.")
            loop.quit()
            return False
        return True

    proxy.connect("g-signal", on_signal)
    GLib.timeout_add_seconds(2, check_window)
    try:
        loop.run()
    except KeyboardInterrupt:
        _call(proxy, "CancelPairing")


def _revoke(args) -> None:
    _call(_bus(), "Revoke", "s", args.device_id)
    print("Pareamento removido.")


def _send_text(args) -> None:
    _call(_bus(), "SendText", "ss", args.device_id, args.text)


def _send_link(args) -> None:
    _call(_bus(), "SendLink", "ss", args.device_id, args.url)


def _send_file(args) -> None:
    path = str(Path(args.path).resolve())
    (transfer_id,) = _call(_bus(), "SendFile", "ss", args.device_id, path, timeout=600_000)
    print(f"Oferta enviada ({transfer_id}).")


MAX_FOLDER_FILES = 500


def expand(paths: list[str]) -> list[Path]:
    """Files as given; a folder becomes the files inside it, without hidden ones or links."""
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).resolve()
        if not path.is_dir():
            files.append(path)
            continue
        for root, dirs, names in os.walk(path):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(names):
                item = Path(root) / name
                if not name.startswith(".") and item.is_file() and not item.is_symlink():
                    files.append(item)
        if len(files) > MAX_FOLDER_FILES:
            sys.exit(f"Erro: a pasta tem mais de {MAX_FOLDER_FILES} arquivos")
    return files


def _send(args) -> None:
    proxy = _bus()
    (devices,) = _call(proxy, "ListDevices")
    if not devices:
        sys.exit("Erro: nenhum celular pareado")
    if args.to:
        target = next((d for d in devices if args.to in (d["id"], d["name"])), None)
        if target is None:
            sys.exit(f"Erro: nenhum celular pareado chamado {args.to}")
    else:
        target = next((d for d in devices if d["connected"]), devices[0])
    files = expand(args.paths)
    if not files:
        sys.exit("Erro: nenhum arquivo para enviar")
    for path in files:
        _call(proxy, "SendFile", "ss", target["id"], str(path), timeout=600_000)
    print(f"Enviando {len(files)} arquivo(s) para {target['name']}.")


def _clip(args) -> None:
    text = args.text if args.text is not None else sys.stdin.read()
    (sent,) = _call(_bus(), "SendClipboard", "s", text)
    if not sent:
        sys.exit("Erro: nenhum celular pareado")


def _clip_image(args) -> None:
    data = Path(args.path).read_bytes()
    mime = "image/png" if data.startswith(protocol.PNG_SIGNATURE) else "image/jpeg"
    (sent,) = _call(_bus(), "SendClipboardImage", "say", mime, data)
    if not sent:
        sys.exit("Erro: nenhum aparelho pareado recebe imagens copiadas")


def _transfers(_args) -> None:
    (items,) = _call(_bus(), "ListTransfers")
    for t in items:
        arrow = "→" if t["direction"] == "out" else "←"
        print(f"{t['id']}  {arrow} {t['name']}  {t['transferred']}/{t['size']}  {t['state']}")


def _history(_args) -> None:
    (items,) = _call(_bus(), "ListActivity")
    for a in items:
        arrow = "→" if a["direction"] == "out" else "←"
        print(f"{a['id']}  {arrow} {a['kind']}  {a['content'][:60]}")


def _forget(args) -> None:
    if args.ids:
        _call(_bus(), "DeleteHistory", "as", args.ids)
    else:
        _call(_bus(), "ClearHistory")


def _transfer_action(method: str):
    return lambda args: _call(_bus(), method, "s", args.transfer_id)


def _client_state(args) -> Path:
    return Path(args.state) if args.state else data_dir() / "reference-client.json"


def _client_pair(args) -> None:
    info = parse_uri(args.uri)
    cred = asyncio.run(client.pair(info, args.name))
    path = _client_state(args)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(cred.to_json())
    print(f"Pareado com {cred.server_name}. Credencial em {path}")


def _client_ping(args) -> None:
    cred = client.Credential.from_json(_client_state(args).read_text())
    server_name, elapsed = asyncio.run(client.ping(cred, args.name))
    print(f"pong de {server_name} em {elapsed * 1000:.1f} ms")


def main() -> None:
    parser = argparse.ArgumentParser(prog="duplex_service")
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("serve", help="inicia o serviço")
    p.add_argument("--host", help="IP da interface de rede local (padrão: detectado e acompanhado)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--name", help="nome mostrado no celular")
    p.set_defaults(run=lambda a: glib_runner().run(_serve(a)))

    sub.add_parser("status", help="estado do serviço e dispositivos").set_defaults(run=_status)
    sub.add_parser("pair", help="abre o pareamento e mostra o QR").set_defaults(run=_pair)
    sub.add_parser("transfers", help="lista transferências").set_defaults(run=_transfers)

    p = sub.add_parser("revoke", help="remove um pareamento")
    p.add_argument("device_id")
    p.set_defaults(run=_revoke)

    for name, func, field in (
        ("send-text", _send_text, "text"),
        ("send-link", _send_link, "url"),
        ("send-file", _send_file, "path"),
    ):
        p = sub.add_parser(name, help=f"envia {field} ao celular")
        p.add_argument("device_id")
        p.add_argument(field)
        p.set_defaults(run=func)

    p = sub.add_parser("send", help="envia arquivos ao celular pareado")
    p.add_argument("--to", help="id ou nome do celular (padrão: o conectado)")
    p.add_argument("paths", nargs="+")
    p.set_defaults(run=_send)

    sub.add_parser("history", help="lista textos e links do histórico").set_defaults(run=_history)
    p = sub.add_parser("forget", help="exclui itens do histórico aqui e no celular (sem ids: limpa tudo)")
    p.add_argument("ids", nargs="*")
    p.set_defaults(run=_forget)

    p = sub.add_parser("clip", help="põe um texto na área de transferência dos celulares conectados")
    p.add_argument("text", nargs="?", help="texto (padrão: lê da entrada)")
    p.set_defaults(run=_clip)

    p = sub.add_parser("clip-image", help="manda uma imagem PNG ou JPEG como se tivesse sido copiada aqui")
    p.add_argument("path")
    p.set_defaults(run=_clip_image)

    for name, method, verb in (
        ("accept", "AcceptTransfer", "aceita"),
        ("reject", "RejectTransfer", "recusa"),
        ("cancel", "CancelTransfer", "cancela"),
    ):
        p = sub.add_parser(name, help=f"{verb} uma transferência")
        p.add_argument("transfer_id")
        p.set_defaults(run=_transfer_action(method))

    for cmd, func, extra in (("client-pair", _client_pair, True), ("client-ping", _client_ping, False)):
        p = sub.add_parser(cmd, help="cliente de referência, para testar sem o celular")
        if extra:
            p.add_argument("uri")
        p.add_argument("--name", default="Cliente de teste")
        p.add_argument("--state", help="arquivo da credencial")
        p.set_defaults(run=func)

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if os.environ.get("DUPLEX_DEBUG") else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        args.run(args)
    except KeyboardInterrupt:
        pass
    except (client.ClientError, ValueError, OSError) as e:
        sys.exit(f"Erro: {e}")


if __name__ == "__main__":
    main()
