"""An append-only record. Each entry includes the hash of the one before, so a later edit shows."""
import hashlib
import json
import sqlite3
import threading


class Ledger:
    def __init__(self, path=":memory:"):
        self.db, self.lock = sqlite3.connect(path, check_same_thread=False), threading.Lock()
        self.db.execute("create table if not exists ledger (n integer primary key, case_id text, body text, prev text, hash text)")

    @staticmethod
    def _hash(prev, body):
        return hashlib.sha256((prev + body).encode()).hexdigest()

    def add(self, case_id, event, at, **detail):
        body = json.dumps(dict(case=case_id, event=event, at=at.isoformat(), **detail), sort_keys=True, default=str, ensure_ascii=False)
        with self.lock, self.db:
            last = self.db.execute("select hash from ledger order by n desc limit 1").fetchone()
            prev = last[0] if last else "start"
            self.db.execute("insert into ledger (case_id, body, prev, hash) values (?,?,?,?)", (case_id, body, prev, self._hash(prev, body)))

    def entries(self, case_id=None):
        q = "select n, body, hash from ledger" + (" where case_id=?" if case_id else "") + " order by n"
        with self.lock:
            rows = self.db.execute(q, (case_id,) if case_id else ()).fetchall()
        return [dict(n=n, hash=h[:12], **json.loads(b)) for n, b, h in rows]

    def first_broken(self):
        """Number of the first entry that doesn't add up, or None."""
        prev = "start"
        with self.lock:
            rows = self.db.execute("select n, body, prev, hash from ledger order by n").fetchall()
        for n, body, p, h in rows:
            if p != prev or h != self._hash(prev, body):
                return n
            prev = h
        return None
