"""Windows-local write-ahead journal; an uncertain handoff is never repeated."""

import hashlib
import json
import sqlite3


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class Journal:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, hash TEXT NOT NULL, frame TEXT NOT NULL, result TEXT)")
        self.db.commit()

    def receive(self, frame):
        key, fingerprint = frame["command_id"], frame["intent_hash"]
        if digest(frame["payload"]) != fingerprint:
            raise ValueError("Intent digest mismatch")
        with self.db:
            row = self.db.execute("SELECT hash FROM commands WHERE id=?", (key,)).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise ValueError("Duplicate command ID with different intent")
                return False
            self.db.execute("INSERT INTO commands VALUES (?,?,?,NULL)", (key, fingerprint, canonical(frame)))
        return True

    def save_result(self, key, result):
        with self.db:
            self.db.execute("UPDATE commands SET result=? WHERE id=?", (canonical(result), key))

    def result(self, key):
        row = self.db.execute("SELECT result FROM commands WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def close(self):
        self.db.close()
