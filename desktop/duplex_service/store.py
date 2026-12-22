import datetime
import hashlib
import hmac
import os
import secrets
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    paired_at: str
    last_seen: str | None
    battery: int | None = None
    charging: bool | None = None
    status_at: str | None = None


@dataclass(frozen=True)
class Activity:
    id: str
    device_id: str
    direction: str
    kind: str
    content: str
    at: str
    delivered: bool


FINAL_STATES = frozenset({"done", "rejected", "cancelled", "failed", "expired"})


@dataclass(frozen=True)
class Transfer:
    id: str
    device_id: str
    direction: str
    name: str
    size: int
    sha256: str
    mime: str
    state: str
    at: str
    transferred: int = 0
    path: str | None = None
    code: str | None = None
    open: bool = False

    @property
    def finished(self) -> bool:
        return self.state in FINAL_STATES


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


_MIGRATIONS = (
    "CREATE TABLE IF NOT EXISTS devices ("
    "id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash BLOB NOT NULL,"
    "paired_at TEXT NOT NULL, last_seen TEXT)",
    "ALTER TABLE devices ADD COLUMN battery INTEGER;"
    "ALTER TABLE devices ADD COLUMN charging INTEGER;"
    "ALTER TABLE devices ADD COLUMN status_at TEXT;"
    "CREATE TABLE activity ("
    "id TEXT NOT NULL, device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,"
    "direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),"
    "kind TEXT NOT NULL CHECK (kind IN ('text', 'link')),"
    "content TEXT NOT NULL, at TEXT NOT NULL, delivered INTEGER NOT NULL,"
    "PRIMARY KEY (device_id, id));"
    "CREATE INDEX activity_at ON activity(at);",
    "CREATE TABLE transfers ("
    "id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,"
    "direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),"
    "name TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, mime TEXT NOT NULL,"
    "state TEXT NOT NULL, at TEXT NOT NULL, transferred INTEGER NOT NULL, path TEXT, code TEXT);"
    "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);",
    "ALTER TABLE transfers ADD COLUMN open INTEGER NOT NULL DEFAULT 0",
    "CREATE TABLE history_outbox ("
    "device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE, item_id TEXT NOT NULL,"
    "PRIMARY KEY (device_id, item_id))",
    # Group member id (SHA-256 of the device's public key) behind this pairing, once known.
    "ALTER TABLE devices ADD COLUMN member TEXT;"
    "CREATE UNIQUE INDEX devices_member ON devices(member)",
)

_FINAL = ", ".join(f"'{state}'" for state in sorted(FINAL_STATES))
_DEVICE_COLUMNS = "id, name, paired_at, last_seen, battery, charging, status_at"
_ACTIVITY_COLUMNS = "id, device_id, direction, kind, content, at, delivered"
_TRANSFER_COLUMNS = "id, device_id, direction, name, size, sha256, mime, state, at, transferred, path, code, open"


def _transfer(row) -> Transfer:
    *head, open_ = row
    return Transfer(*head, open=bool(open_))


def _device(row) -> Device:
    *head, battery, charging, status_at = row
    return Device(*head, battery, None if charging is None else bool(charging), status_at)


def _activity(row) -> Activity:
    *head, delivered = row
    return Activity(*head, bool(delivered))


class DeviceStore:
    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def _migrate(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            self._db.executescript(f"BEGIN; {script}; PRAGMA user_version = {number}; COMMIT;")

    def add(self, name: str) -> tuple[str, str]:
        device_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        with self._db:
            self._db.execute(
                "INSERT INTO devices (id, name, token_hash, paired_at) VALUES (?, ?, ?, ?)",
                (device_id, name, _hash(token), now()),
            )
        return device_id, token

    def authenticate(self, device_id: str, token: str) -> Device | None:
        row = self._db.execute("SELECT token_hash FROM devices WHERE id = ?", (device_id,)).fetchone()
        if row is None or not hmac.compare_digest(row[0], _hash(token)):
            return None
        return self.get(device_id)

    def get(self, device_id: str) -> Device | None:
        row = self._db.execute(f"SELECT {_DEVICE_COLUMNS} FROM devices WHERE id = ?", (device_id,)).fetchone()
        return None if row is None else _device(row)

    def exists(self, device_id: str) -> bool:
        return self._db.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone() is not None

    def touch(self, device_id: str) -> None:
        with self._db:
            self._db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now(), device_id))

    def set_status(self, device_id: str, battery: int, charging: bool) -> None:
        with self._db:
            self._db.execute(
                "UPDATE devices SET battery = ?, charging = ?, status_at = ? WHERE id = ?",
                (battery, int(charging), now(), device_id),
            )

    def list(self) -> list[Device]:
        rows = self._db.execute(f"SELECT {_DEVICE_COLUMNS} FROM devices ORDER BY paired_at")
        return [_device(row) for row in rows]

    def reissue(self, device_id: str) -> str:
        """A new token for an existing pairing; the old one stops working."""
        token = secrets.token_urlsafe(32)
        with self._db:
            self._db.execute("UPDATE devices SET token_hash = ? WHERE id = ?", (_hash(token), device_id))
        return token

    def set_member(self, device_id: str, member: str) -> None:
        with self._db:
            # A member is behind at most one pairing; an older pairing of the same device loses the link.
            self._db.execute("UPDATE devices SET member = NULL WHERE member = ? AND id != ?", (member, device_id))
            self._db.execute("UPDATE devices SET member = ? WHERE id = ?", (member, device_id))

    def device_for_member(self, member: str) -> str | None:
        row = self._db.execute("SELECT id FROM devices WHERE member = ?", (member,)).fetchone()
        return None if row is None else row[0]

    def members(self) -> dict[str, str]:
        """Pairing id -> group member id, for pairings linked to the group."""
        return dict(self._db.execute("SELECT id, member FROM devices WHERE member IS NOT NULL"))

    def remove(self, device_id: str) -> bool:
        with self._db:
            return self._db.execute("DELETE FROM devices WHERE id = ?", (device_id,)).rowcount > 0

    def add_activity(self, item: Activity) -> bool:
        """Returns False when this message id was already recorded for the device."""
        with self._db:
            cur = self._db.execute(
                f"INSERT OR IGNORE INTO activity ({_ACTIVITY_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (item.id, item.device_id, item.direction, item.kind, item.content, item.at, int(item.delivered)),
            )
        return cur.rowcount > 0

    def mark_delivered(self, device_id: str, activity_id: str) -> Activity | None:
        with self._db:
            cur = self._db.execute(
                "UPDATE activity SET delivered = 1 WHERE device_id = ? AND id = ? AND delivered = 0",
                (device_id, activity_id),
            )
        if cur.rowcount == 0:
            return None
        row = self._db.execute(
            f"SELECT {_ACTIVITY_COLUMNS} FROM activity WHERE device_id = ? AND id = ?", (device_id, activity_id)
        ).fetchone()
        return _activity(row)

    def activity(self, limit: int = 200) -> list[Activity]:
        rows = self._db.execute(f"SELECT {_ACTIVITY_COLUMNS} FROM activity ORDER BY at DESC, rowid DESC LIMIT ?", (limit,))
        return [_activity(row) for row in rows]

    def history_ids(self) -> list[str]:
        rows = self._db.execute(
            "SELECT id FROM activity UNION ALL SELECT id FROM transfers WHERE state IN ({})".format(_FINAL)
        )
        return [row[0] for row in rows]

    def delete_history(self, ids: list[str], device_id: str | None = None) -> dict[str, list[str]]:
        """Deletes finished items; returns what was deleted, by the device it belongs to."""
        deleted: dict[str, list[str]] = {}
        only = "" if device_id is None else " AND device_id = ?"
        extra = () if device_id is None else (device_id,)
        with self._db:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ", ".join("?" * len(chunk))
                for table, final in (("activity", ""), ("transfers", f" AND state IN ({_FINAL})")):
                    where = f"id IN ({marks}){final}{only}"
                    rows = self._db.execute(f"SELECT device_id, id FROM {table} WHERE {where}", (*chunk, *extra))
                    for owner, item_id in rows.fetchall():
                        deleted.setdefault(owner, []).append(item_id)
                    self._db.execute(f"DELETE FROM {table} WHERE {where}", (*chunk, *extra))
        return deleted

    def queue_history_delete(self, device_id: str, ids: list[str]) -> None:
        with self._db:
            self._db.executemany(
                "INSERT OR IGNORE INTO history_outbox (device_id, item_id) VALUES (?, ?)",
                [(device_id, i) for i in ids],
            )

    def pending_history_deletes(self, device_id: str) -> list[str]:
        rows = self._db.execute("SELECT item_id FROM history_outbox WHERE device_id = ? ORDER BY rowid", (device_id,))
        return [row[0] for row in rows]

    def drop_history_deletes(self, device_id: str, ids: list[str]) -> None:
        with self._db:
            self._db.executemany(
                "DELETE FROM history_outbox WHERE device_id = ? AND item_id = ?", [(device_id, i) for i in ids]
            )

    def save_transfer(self, item: Transfer) -> None:
        values = tuple(getattr(item, c.strip()) for c in _TRANSFER_COLUMNS.split(","))
        with self._db:
            self._db.execute(
                f"INSERT OR REPLACE INTO transfers ({_TRANSFER_COLUMNS}) VALUES ({', '.join('?' * len(values))})",
                values,
            )

    def transfers(self, limit: int = 200) -> list[Transfer]:
        rows = self._db.execute(f"SELECT {_TRANSFER_COLUMNS} FROM transfers ORDER BY at DESC LIMIT ?", (limit,))
        return [_transfer(row) for row in rows]

    def setting(self, key: str, default: str | None = None) -> str | None:
        row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return default if row is None else row[0]

    def set_setting(self, key: str, value: str) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))

    def close(self) -> None:
        self._db.close()
