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


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class DeviceStore:
    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS devices ("
            "id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash BLOB NOT NULL,"
            "paired_at TEXT NOT NULL, last_seen TEXT)"
        )
        self._db.commit()

    def add(self, name: str) -> tuple[str, str]:
        device_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        with self._db:
            self._db.execute(
                "INSERT INTO devices (id, name, token_hash, paired_at) VALUES (?, ?, ?, ?)",
                (device_id, name, _hash(token), _now()),
            )
        return device_id, token

    def authenticate(self, device_id: str, token: str) -> Device | None:
        row = self._db.execute(
            "SELECT token_hash, name, paired_at, last_seen FROM devices WHERE id = ?",
            (device_id,),
        ).fetchone()
        if row is None or not hmac.compare_digest(row[0], _hash(token)):
            return None
        return Device(device_id, row[1], row[2], row[3])

    def exists(self, device_id: str) -> bool:
        return self._db.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone() is not None

    def touch(self, device_id: str) -> None:
        with self._db:
            self._db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (_now(), device_id))

    def list(self) -> list[Device]:
        rows = self._db.execute("SELECT id, name, paired_at, last_seen FROM devices ORDER BY paired_at")
        return [Device(*row) for row in rows]

    def remove(self, device_id: str) -> bool:
        with self._db:
            return self._db.execute("DELETE FROM devices WHERE id = ?", (device_id,)).rowcount > 0

    def close(self) -> None:
        self._db.close()
