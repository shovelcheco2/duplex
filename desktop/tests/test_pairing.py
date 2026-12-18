import json
import stat
from pathlib import Path

import pytest

from duplex_service.identity import load_or_create
from duplex_service.pairing import (
    MAX_FAILURES,
    PairingError,
    PairingInfo,
    PairingWindow,
    b64encode,
    build_uri,
    parse_uri,
)
from duplex_service.store import DeviceStore


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_window_accepts_secret_once():
    window = PairingWindow()
    window.claim(b64encode(window.secret))
    assert not window.is_open
    with pytest.raises(PairingError, match="pairing_closed"):
        window.claim(b64encode(window.secret))


def test_window_expires():
    clock = Clock()
    window = PairingWindow(ttl=120, clock=clock)
    clock.now = 120
    with pytest.raises(PairingError, match="pairing_closed"):
        window.claim(b64encode(window.secret))


def test_window_closes_after_repeated_wrong_secrets():
    window = PairingWindow()
    for _ in range(MAX_FAILURES):
        with pytest.raises(PairingError, match="pairing_invalid"):
            window.claim(b64encode(b"x" * 32))
    with pytest.raises(PairingError, match="pairing_closed"):
        window.claim(b64encode(window.secret))


@pytest.mark.parametrize("bad", [None, 42, "", "not base64 !!", "é"])
def test_window_rejects_garbage(bad):
    with pytest.raises(PairingError, match="pairing_invalid"):
        PairingWindow().claim(bad)


PAIRING = json.loads((Path(__file__).parents[2] / "protocol" / "fixtures" / "pairing.json").read_text())


@pytest.mark.parametrize("case", PAIRING["valid"])
def test_uri_matches_fixture(case):
    info = parse_uri(case["uri"])
    assert (info.host, info.port, b64encode(info.fingerprint), b64encode(info.secret), info.name) == (
        case["host"], case["port"], case["fp"], case["s"], case["name"]
    )
    assert build_uri(info) == case["uri"]


@pytest.mark.parametrize("uri", PAIRING["invalid"])
def test_uri_rejects_invalid(uri):
    with pytest.raises(ValueError):
        parse_uri(uri)


def test_identity_is_private_and_stable(tmp_path):
    first = load_or_create(tmp_path / "id")
    assert stat.S_IMODE(first.key_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "id").stat().st_mode) == 0o700
    assert load_or_create(tmp_path / "id").fingerprint == first.fingerprint


def test_store_keeps_only_token_hash(tmp_path):
    path = tmp_path / "devices.db"
    store = DeviceStore(path)
    device_id, token = store.add("Pixel")
    assert token.encode() not in path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert store.authenticate(device_id, token).name == "Pixel"
    assert store.authenticate(device_id, token + "x") is None
    assert store.remove(device_id)
    assert store.authenticate(device_id, token) is None
