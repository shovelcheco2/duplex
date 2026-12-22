import json
import random
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from duplex_service import group
from duplex_service.group import Group, Signer, State, join_text, parse_sync
from duplex_service.identity import load_or_create

FIXTURE = json.loads((Path(__file__).parents[2] / "protocol" / "fixtures" / "group.json").read_text())


def test_fixture_state_is_the_same_whatever_the_order():
    for seed in range(20):
        payload = json.loads(json.dumps(FIXTURE["state"]))
        rng = random.Random(seed)
        for key in ("members", "profiles", "removals"):
            rng.shuffle(payload[key])
        state = State.adopt(*parse_sync(payload))
        assert sorted(m.id for m in state.valid_members()) == FIXTURE["valid"]
        assert not any(state.valid(i) for i in FIXTURE["removed"] + FIXTURE["rejected"])


def test_fixture_join_signature_checks_out():
    join = FIXTURE["join"]
    state = State.adopt(*parse_sync(FIXTURE["state"]))
    key = state.members[join["member"]].key
    assert group.verify(key, join_text(join["group"], join["pin"], join["member"], join["at"]), join["sig"])
    assert not group.verify(key, join_text(join["group"], join["pin"], join["member"], join["at"] + 1), join["sig"])


class Phone:
    """A phone's side, enough to sign records like the Android app does."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        spki = self.key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.public = group.base64.b64encode(spki).decode()
        self.id = group.member_id(spki)

    def sign(self, text: str) -> str:
        from cryptography.hazmat.primitives import hashes

        return group.base64.b64encode(self.key.sign(text.encode(), ec.ECDSA(hashes.SHA256()))).decode()


def computer(tmp_path: Path, name: str, clock) -> Group:
    identity = load_or_create(tmp_path / name)
    return Group(tmp_path / f"{name}.json", Signer(identity.key_path, identity.fingerprint), clock=clock)


def test_found_admit_and_carry_over_to_a_second_computer(tmp_path):
    t = [1_000]
    clock = lambda: t[0]  # noqa: E731
    a = computer(tmp_path, "a", clock)
    assert a.id is None
    a.found("Notebook", ["192.168.15.10:41730"])
    assert a.id == a.signer.id
    phone = Phone()
    assert a.admit("phone", phone.public, None).id == phone.id
    assert a.admit("phone", phone.public, None).at == a.state.members[phone.id].at

    b = computer(tmp_path, "b", clock)
    # The phone admits the second computer and hands it the state.
    draft = group.Member(b.signer.id, "computer", b.signer.key, b.signer.pin, phone.id, 2_000, "")
    admission = group.Member(**{**draft.__dict__, "sig": phone.sign(draft.text(a.id))})
    payload = a.state.payload() | {"members": a.state.payload()["members"] + [admission.to_dict()]}
    assert not b.receive(payload, adopt=False)
    assert b.receive(payload, adopt=True)
    assert b.id == a.id and b.state.valid(phone.id)
    assert a.receive(b.state.payload(), adopt=False)
    assert a.state.valid(b.signer.id)

    b.set_profile("Casa", ["192.168.15.20:41730", "100.64.0.2:41730"])
    assert a.receive(b.state.payload(), adopt=False)
    assert a.state.profiles[b.signer.id].addresses == ("192.168.15.20:41730", "100.64.0.2:41730")
    assert not a.receive(b.state.payload(), adopt=False)

    reloaded = computer(tmp_path, "b", clock)
    assert reloaded.state.payload() == b.state.payload()


def test_removal_spreads_and_readmission_needs_a_later_admission(tmp_path):
    t = [1_000]
    clock = lambda: t[0]  # noqa: E731
    a = computer(tmp_path, "a", clock)
    a.found("Notebook", [])
    phone = Phone()
    a.admit("phone", phone.public, None)
    t[0] = 1_500
    assert a.remove(phone.id)
    assert not a.state.valid(phone.id)
    assert not a.remove(phone.id)
    t[0] = 1_200  # clock went back; the new admission still comes after the removal
    readmitted = a.admit("phone", phone.public, None)
    assert readmitted.at > a.state.removals[phone.id].at
    assert a.state.valid(phone.id)


def test_outsiders_and_other_groups_are_ignored(tmp_path):
    clock = lambda: 1_000  # noqa: E731
    a = computer(tmp_path, "a", clock)
    a.found("A", [])
    other = computer(tmp_path, "o", clock)
    other.found("O", [])
    assert not a.receive(other.state.payload(), adopt=True)
    stranger = Phone()
    draft = group.Member(stranger.id, "phone", stranger.public, None, stranger.id, 1_100, "")
    forged = group.Member(**{**draft.__dict__, "sig": stranger.sign(draft.text(a.id))})
    assert not a.receive(a.state.payload() | {"members": [forged.to_dict()]}, adopt=False)
    assert not a.state.valid(stranger.id)
    draft = group.Removal(a.signer.id, stranger.id, 1_200, "")
    removal = group.Removal(draft.id, draft.by, draft.at, stranger.sign(draft.text(a.id)))
    assert not a.receive(a.state.payload() | {"removals": [removal.to_dict()]}, adopt=False)
    assert a.state.valid(a.signer.id)


def test_join_request_checks_membership_signature_and_clock(tmp_path):
    t = [10_000_000]
    clock = lambda: t[0]  # noqa: E731
    a = computer(tmp_path, "a", clock)
    a.found("A", [])
    phone = Phone()
    a.admit("phone", phone.public, None)
    sig = phone.sign(join_text(a.id, a.signer.pin, phone.id, t[0]))
    assert a.check_join(phone.id, t[0], sig) is None
    assert a.check_join(phone.id, t[0], phone.sign(join_text(a.id, "outro-pin", phone.id, t[0]))) == "not_member"
    assert a.check_join(phone.id, t[0] - group.JOIN_WINDOW_MS - 1, sig) == "stale"
    stranger = Phone()
    assert a.check_join(stranger.id, t[0], stranger.sign(join_text(a.id, a.signer.pin, stranger.id, t[0]))) == "not_member"
    assert a.check_join(a.signer.id, t[0], sig) == "not_member"
    t[0] += 1
    a.remove(phone.id)
    assert a.check_join(phone.id, t[0], phone.sign(join_text(a.id, a.signer.pin, phone.id, t[0]))) == "not_member"


def test_leaving_forgets_the_group(tmp_path):
    a = computer(tmp_path, "a", lambda: 1_000)
    a.found("A", [])
    a.leave()
    assert a.id is None and computer(tmp_path, "a", lambda: 1_000).id is None
