"""An ordered, run-scoped room for AutoLab's local CPU demonstration."""

import sqlite3
from contextlib import closing
from pathlib import Path


PARTICIPANTS = frozenset({"human", "ranger_piper", "xarm"})


class Room:
    def __init__(self, database, run_id, actor):
        if actor not in PARTICIPANTS:
            raise ValueError("unknown room participant")
        self.database = database
        self.run_id = run_id
        self.actor = actor
        # The room store is created by its first message, so binding or reading a room writes nothing.

    def post(self, client_key, text, audience=None):
        if not client_key or not text or len(client_key) > 128 or len(text) > 4096:
            raise ValueError("message key or text is outside limits")
        if audience is not None and audience not in PARTICIPANTS:
            raise ValueError("unknown recipient")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, actor TEXT NOT NULL,
                client_key TEXT NOT NULL, audience TEXT, text TEXT NOT NULL,
                UNIQUE(run_id, actor, client_key)
            )""")
            db.execute("""INSERT OR IGNORE INTO messages (run_id, actor, client_key, audience, text)
                          VALUES (?, ?, ?, ?, ?)""", (self.run_id, self.actor, client_key, audience, text))
            message = dict(db.execute("""SELECT seq, actor, audience, text FROM messages
                                        WHERE run_id = ? AND actor = ? AND client_key = ?""",
                                      (self.run_id, self.actor, client_key)).fetchone())
            if message["text"] != text or message["audience"] != audience:
                raise ValueError("message key is already bound to different content")
            return message

    def read(self, after=0):
        if after < 0:
            raise ValueError("message cursor must be nonnegative")
        path = Path(self.database)
        if not path.is_file():
            return {"messages": [], "after": after}
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if db.execute("SELECT name FROM sqlite_master WHERE name = 'messages'").fetchone() is None:
                return {"messages": [], "after": after}
            rows = db.execute("""SELECT seq, actor, audience, text FROM messages
                                 WHERE run_id = ? AND seq > ?
                                 AND (audience IS NULL OR audience = ? OR actor = ?)
                                 ORDER BY seq LIMIT 100""",
                              (self.run_id, after, self.actor, self.actor))
            messages = [dict(row) for row in rows]
        return {"messages": messages, "after": messages[-1]["seq"] if messages else after}
