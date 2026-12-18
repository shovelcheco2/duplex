import argparse
import asyncio
import ipaddress
import logging
import os
import socket
import sys
from pathlib import Path

import qrcode

from . import client
from .hub import Hub
from .identity import load_or_create
from .pairing import PairingInfo, build_uri, parse_uri
from .server import DuplexServer, bind, start
from .store import DeviceStore

DEFAULT_PORT = 41730


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "duplex"


def lan_address() -> str | None:
    # Connecting a UDP socket sends nothing; it only asks the kernel which
    # local address the default route would use.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            return None
        return s.getsockname()[0]


async def stdin_approver():
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)

    async def approve(name: str, address: str) -> bool:
        print(f"\nAceitar o dispositivo {name!r} ({address})? [s/N] ", end="", flush=True)
        answer = (await reader.readline()).decode().strip().lower()
        return answer in ("s", "sim")

    return approve


async def _serve(args) -> None:
    host = args.host or lan_address()
    if host is None:
        sys.exit("Não achei o IP da rede local. Informe com --host.")
    if ipaddress.ip_address(host).is_unspecified:
        sys.exit("Escolha o IP de uma interface (não 0.0.0.0 ou ::).")
    root = data_dir()
    identity = load_or_create(root / "identity")
    store = DeviceStore(root / "devices.db")
    name = args.name or socket.gethostname()
    server = DuplexServer(identity, Hub(store, name), await stdin_approver())
    sock = bind(host, args.port)
    port = sock.getsockname()[1]
    runner = await start(server, sock)
    print(f"Duplex ouvindo em {host}:{port}. Ctrl+C para sair.")
    if args.pair:
        window = server.open_pairing()
        uri = build_uri(PairingInfo(host, port, identity.fingerprint, window.secret, name))
        qr = qrcode.QRCode(border=2)
        qr.add_data(uri)
        qr.print_ascii(invert=True)
        print(f"Escaneie no celular em até 2 minutos, ou cole o código:\n{uri}")
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        store.close()


def _devices(_args) -> None:
    store = DeviceStore(data_dir() / "devices.db")
    devices = store.list()
    if not devices:
        print("Nenhum dispositivo pareado.")
    for d in devices:
        print(f"{d.id}  {d.name}  pareado {d.paired_at}  visto {d.last_seen or 'nunca'}")


def _revoke(args) -> None:
    store = DeviceStore(data_dir() / "devices.db")
    if not store.remove(args.device_id):
        sys.exit("Dispositivo não encontrado.")
    print("Pareamento removido.")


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
    p.add_argument("--host", help="IP da interface de rede local (padrão: detectado)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--name", help="nome mostrado no celular")
    p.add_argument("--pair", action="store_true", help="abre janela de pareamento com QR")
    p.set_defaults(run=lambda a: asyncio.run(_serve(a)))

    p = sub.add_parser("devices", help="lista dispositivos pareados")
    p.set_defaults(run=_devices)

    p = sub.add_parser("revoke", help="remove um pareamento")
    p.add_argument("device_id")
    p.set_defaults(run=_revoke)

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
