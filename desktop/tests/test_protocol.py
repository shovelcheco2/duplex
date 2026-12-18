import json
from pathlib import Path

import pytest

from duplex_service import protocol

FIXTURES = json.loads((Path(__file__).parents[2] / "protocol/fixtures/messages.json").read_text())


@pytest.mark.parametrize("obj", FIXTURES["valid"], ids=lambda o: o["type"])
def test_valid_messages_parse(obj):
    msg = protocol.parse(json.dumps(obj))
    assert (msg.type, msg.id, msg.payload) == (obj["type"], obj["id"], obj["payload"])


@pytest.mark.parametrize("case", FIXTURES["invalid"], ids=lambda c: c["error"])
def test_invalid_messages_rejected(case):
    with pytest.raises(protocol.ProtocolError) as info:
        protocol.parse(case["raw"])
    assert info.value.code == case["error"]


def test_oversized_message_rejected_before_parsing():
    raw = protocol.build("hello", {"name": "x", "capabilities": ["a" * 32] * 2100})
    with pytest.raises(protocol.ProtocolError) as info:
        protocol.parse(raw)
    assert info.value.code == "too_large"


def test_build_round_trips():
    msg = protocol.parse(protocol.build("ping", {}))
    assert msg.type == "ping" and protocol.is_uuid(msg.id)
