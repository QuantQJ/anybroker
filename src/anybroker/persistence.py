"""Local SQLite intent journal. No credentials or broker payloads are stored."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path


class SubmissionStore:
    def __init__(self, path, scope):
        self.path = Path(path).expanduser()
        self.scope = scope
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise sqlite3.DatabaseError('unsupported submission registry version')
            db.execute("""CREATE TABLE IF NOT EXISTS submissions (
                scope TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                symbol TEXT NOT NULL, state TEXT NOT NULL, order_id TEXT NOT NULL,
                PRIMARY KEY (scope, key))""")
            db.execute('PRAGMA user_version=1')

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute('PRAGMA synchronous=FULL')
        return db

    def load(self):
        with closing(self._connect()) as db:
            return [
                dict(
                    zip(
                        ('key', 'fingerprint', 'symbol', 'state', 'order_id'),
                        row,
                        strict=True,
                    )
                )
                for row in db.execute(
                    'SELECT key, fingerprint, symbol, state, order_id FROM submissions WHERE scope=?',
                    (self.scope,),
                )
            ]

    def claim(self, submission):
        # Atomic primary-key insertion closes the check/send race between processes.
        with closing(self._connect()) as db, db:
            try:
                db.execute(
                    'INSERT INTO submissions VALUES (?, ?, ?, ?, ?, ?)',
                    (
                        self.scope,
                        submission.key,
                        submission.fingerprint,
                        submission.symbol,
                        'in_flight',
                        '',
                    ),
                )
            except sqlite3.IntegrityError:
                return False
        return True

    def save(self, submission):
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                'UPDATE submissions SET state=?, order_id=?, symbol=? WHERE scope=? AND key=?',
                (
                    submission.state,
                    submission.order_id,
                    submission.symbol,
                    self.scope,
                    submission.key,
                ),
            )
            if cursor.rowcount != 1:
                raise sqlite3.DatabaseError('submission record disappeared')

    def delete(self, key):
        with closing(self._connect()) as db, db:
            db.execute(
                'DELETE FROM submissions WHERE scope=? AND key=?', (self.scope, key)
            )
