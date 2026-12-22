import base64
import binascii
import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

MAX_MEMBERS = 32
MAX_REMOVALS = 64
MAX_ADDRESSES = 4
JOIN_WINDOW_MS = 5 * 60 * 1000
# Each device signs with its own clock; an admission may carry a time a little before its signer's.
CLOCK_SKEW_MS = 10 * 60 * 1000
KINDS = ("phone", "computer")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def member_id(spki: bytes) -> str:
    return b64url(hashlib.sha256(spki).digest())


def now_ms() -> int:
    return int(time.time() * 1000)


def _spki(key: str) -> bytes | None:
    try:
        return base64.b64decode(key, validate=True)
    except (binascii.Error, ValueError):
        return None


def verify(key: str, text: str, sig: str) -> bool:
    spki = _spki(key)
    try:
        public = serialization.load_der_public_key(spki) if spki else None
        signature = base64.b64decode(sig, validate=True)
    except (ValueError, binascii.Error, TypeError):
        return False
    if not isinstance(public, ec.EllipticCurvePublicKey) or public.curve.name != "secp256r1":
        return False
    try:
        public.verify(signature, text.encode(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return True


@dataclass(frozen=True)
class Member:
    id: str
    kind: str
    key: str
    pin: str | None
    by: str
    at: int
    sig: str

    def text(self, group: str) -> str:
        return "\n".join(["duplex-member-v1", group, self.id, self.kind, self.key, self.pin or "", self.by, str(self.at)])

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.pin is None:
            del d["pin"]
        return d


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    addresses: tuple[str, ...]
    at: int
    sig: str

    def text(self, group: str) -> str:
        return "\n".join(["duplex-profile-v1", group, self.id, self.name, " ".join(self.addresses), str(self.at)])

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "addresses": list(self.addresses), "at": self.at, "sig": self.sig}


@dataclass(frozen=True)
class Removal:
    id: str
    by: str
    at: int
    sig: str

    def text(self, group: str) -> str:
        return "\n".join(["duplex-removal-v1", group, self.id, self.by, str(self.at)])

    def to_dict(self) -> dict:
        return asdict(self)


def join_text(group: str, pin: str, member: str, at: int) -> str:
    return "\n".join(["duplex-join-v1", group, pin, member, str(at)])


def parse_sync(payload: dict) -> tuple[str, list[Member], list[Profile], list[Removal]]:
    """The payload was already checked by protocol.py; this only builds the records."""
    members = [Member(m["id"], m["kind"], m["key"], m.get("pin"), m["by"], m["at"], m["sig"]) for m in payload["members"]]
    profiles = [Profile(p["id"], p["name"], tuple(p["addresses"]), p["at"], p["sig"]) for p in payload["profiles"]]
    removals = [Removal(r["id"], r["by"], r["at"], r["sig"]) for r in payload["removals"]]
    return payload["group"], members, profiles, removals


@dataclass
class State:
    group: str | None = None
    members: dict[str, Member] = field(default_factory=dict)
    profiles: dict[str, Profile] = field(default_factory=dict)
    removals: dict[str, Removal] = field(default_factory=dict)

    def valid(self, mid: str) -> bool:
        return self.valid_at(mid, 1 << 63)

    def valid_at(self, mid: str, t: int, seen: frozenset = frozenset()) -> bool:
        """Admitted by t, not removed between admission and t, and so was whoever admitted it.

        Depends only on the records, not on the order they arrived in, so every member agrees.
        A removed device cannot backdate records to get around this: its pairings are revoked,
        and records only travel over paired sessions.
        """
        member = self.members.get(mid)
        if member is None or member.at > t + CLOCK_SKEW_MS or mid in seen:
            return False
        removal = self.removals.get(mid)
        if removal is not None and member.at <= removal.at <= t:
            return False
        if member.by == mid:
            return mid == self.group
        return self.valid_at(member.by, member.at, seen | {mid})

    def valid_members(self) -> list[Member]:
        return [m for m in self.members.values() if self.valid(m.id)]

    def payload(self) -> dict:
        return {
            "group": self.group,
            "members": [m.to_dict() for m in self.members.values()],
            "profiles": [p.to_dict() for p in self.profiles.values() if p.id in self.members],
            "removals": [r.to_dict() for r in self.removals.values()],
        }

    def _member_ok(self, m: Member) -> bool:
        spki = _spki(m.key)
        if m.kind not in KINDS or spki is None or member_id(spki) != m.id or (m.kind == "computer") != (m.pin is not None):
            return False
        if m.by == m.id:
            return m.id == self.group and verify(m.key, m.text(self.group), m.sig)
        signer = self.members.get(m.by)
        return signer is not None and self.valid_at(m.by, m.at) and verify(signer.key, m.text(self.group), m.sig)

    def _accept_member(self, m: Member) -> bool:
        current = self.members.get(m.id)
        if current is not None and (current.at >= m.at or current.key != m.key):
            return False
        if not self._member_ok(m):
            return False
        self.members[m.id] = m
        return True

    def _accept_profile(self, p: Profile) -> bool:
        current = self.profiles.get(p.id)
        if current is not None and current.at >= p.at:
            return False
        if not self.valid(p.id) or not verify(self.members[p.id].key, p.text(self.group), p.sig):
            return False
        self.profiles[p.id] = p
        return True

    def _accept_removal(self, r: Removal) -> bool:
        current = self.removals.get(r.id)
        if current is not None and current.at >= r.at:
            return False
        signer = self.members.get(r.by)
        # The removed member may sign its own removal (leaving).
        if signer is None or not (self.valid_at(r.by, r.at) or r.by == r.id) or not verify(signer.key, r.text(self.group), r.sig):
            return False
        self.removals[r.id] = r
        return True

    def merge(self, members: list[Member], profiles: list[Profile], removals: list[Removal]) -> bool:
        """Accepts what a currently valid member signed, repeating until nothing new; True if anything changed."""
        changed = False
        pending_m, pending_r = list(members), list(removals)
        progress = True
        while progress:
            progress = False
            for m in list(pending_m):
                if self._accept_member(m):
                    pending_m.remove(m)
                    progress = changed = True
            for r in list(pending_r):
                if self._accept_removal(r):
                    pending_r.remove(r)
                    progress = changed = True
        for p in profiles:
            changed = self._accept_profile(p) or changed
        return changed

    @classmethod
    def adopt(cls, group: str, members: list[Member], profiles: list[Profile], removals: list[Removal]) -> "State":
        """A whole state from a paired device; only what chains to the founder survives."""
        state = cls(group)
        state.merge(members, profiles, removals)
        return state

    def to_json(self) -> dict:
        return {"v": 1, **self.payload()}

    @classmethod
    def from_json(cls, data: dict) -> "State":
        group, members, profiles, removals = parse_sync(data)
        state = cls(group)
        state.members = {m.id: m for m in members}
        state.profiles = {p.id: p for p in profiles}
        state.removals = {r.id: r for r in removals}
        return state


class Signer:
    """This computer's group identity: the key of its TLS certificate."""

    def __init__(self, key_path: Path, cert_pin: bytes):
        self._key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        spki = self._key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.key = base64.b64encode(spki).decode()
        self.id = member_id(spki)
        self.pin = b64url(cert_pin)

    def sign(self, text: str) -> str:
        return base64.b64encode(self._key.sign(text.encode(), ec.ECDSA(hashes.SHA256()))).decode()


class Group:
    """This computer's copy of the group, saved after every change."""

    def __init__(self, path: Path, signer: Signer, clock=now_ms):
        self.path = path
        self.signer = signer
        self._clock = clock
        self.state = self._load()

    def _load(self) -> State:
        try:
            return State.from_json(json.loads(self.path.read_text()))
        except (OSError, ValueError, KeyError, TypeError):
            return State()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.state.to_json(), f)
        os.replace(tmp, self.path)

    @property
    def id(self) -> str | None:
        return self.state.group if self.state.valid(self.signer.id) else None

    def _after(self, *records) -> int:
        """Now, or just after the records a new one has to supersede if the clock went back."""
        return max([self._clock(), *(r.at + 1 for r in records if r is not None)])

    def found(self, name: str, addresses: list[str]) -> None:
        state = State(self.signer.id)
        me = Member(self.signer.id, "computer", self.signer.key, self.signer.pin, self.signer.id, self._clock(), "")
        state.members[me.id] = Member(**{**asdict(me), "sig": self.signer.sign(me.text(state.group))})
        self.state = state
        self.set_profile(name, addresses)

    def admit(self, kind: str, key: str, pin: str | None) -> Member | None:
        spki = _spki(key)
        if self.id is None or spki is None:
            return None
        mid = member_id(spki)
        if self.state.valid(mid):
            return self.state.members[mid]
        draft = Member(mid, kind, key, pin, self.signer.id, self._after(self.state.removals.get(mid)), "")
        member = Member(**{**asdict(draft), "sig": self.signer.sign(draft.text(self.state.group))})
        if not self.state.merge([member], [], []):
            return None
        self.save()
        return member

    def set_profile(self, name: str, addresses: list[str]) -> bool:
        current = self.state.profiles.get(self.signer.id)
        if self.id is None or (current and current.name == name and list(current.addresses) == addresses):
            return False
        draft = Profile(self.signer.id, name, tuple(addresses[:MAX_ADDRESSES]), self._after(current), "")
        profile = Profile(draft.id, draft.name, draft.addresses, draft.at, self.signer.sign(draft.text(self.state.group)))
        self.state.profiles[profile.id] = profile
        self.save()
        return True

    def remove(self, mid: str) -> bool:
        if self.id is None or not self.state.valid(mid):
            return False
        draft = Removal(mid, self.signer.id, self._after(self.state.members[mid], self.state.removals.get(mid)), "")
        removal = Removal(mid, draft.by, draft.at, self.signer.sign(draft.text(self.state.group)))
        self.state.removals[mid] = removal
        self.save()
        return True

    def receive(self, payload: dict, adopt: bool) -> bool:
        """Merges a group.sync; with adopt, a computer without a group takes the sender's. True if it changed."""
        group, members, profiles, removals = parse_sync(payload)
        if self.id is None:
            if not adopt:
                return False
            state = State.adopt(group, members, profiles, removals)
            if not state.valid(self.signer.id):
                return False
            self.state = state
            self.save()
            return True
        if group != self.state.group or not self.state.merge(members, profiles, removals):
            return False
        self.save()
        return True

    def check_join(self, member: str, at: int, sig: str) -> str | None:
        """None when the request is good, else the error code."""
        if abs(self._clock() - at) > JOIN_WINDOW_MS:
            return "stale"
        record = self.state.members.get(member)
        if (
            self.id is None or record is None or not self.state.valid(member) or member == self.signer.id
            or not verify(record.key, join_text(self.state.group, self.signer.pin, member, at), sig)
        ):
            return "not_member"
        return None

    def join_request(self, computer: Member, device_name: str) -> dict:
        """What this computer posts to another computer of the group to get a credential there."""
        at = self._clock()
        return {
            "v": 1, "group": self.state.group, "member": self.signer.id, "at": at, "device_name": device_name,
            "sig": self.signer.sign(join_text(self.state.group, computer.pin, self.signer.id, at)),
            "state": self.state.payload(),
        }

    def computers(self) -> list[Member]:
        """The other computers of the group."""
        return [m for m in self.state.valid_members() if m.kind == "computer" and m.id != self.signer.id]

    def leave(self) -> None:
        self.state = State()
        self.save()
