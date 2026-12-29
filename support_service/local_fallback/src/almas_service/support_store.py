# -*- coding: utf-8 -*-
"""SQLite persistence for ALMAS Service tickets and conversations."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class SupportStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _db(self):
        conn = sqlite3.connect(str(self.path), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
              chat_id TEXT PRIMARY KEY, username TEXT NOT NULL DEFAULT '',
              first_name TEXT NOT NULL DEFAULT '', last_name TEXT NOT NULL DEFAULT '',
              first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tickets (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              code TEXT UNIQUE NOT NULL, chat_id TEXT NOT NULL,
              username TEXT NOT NULL DEFAULT '', first_name TEXT NOT NULL DEFAULT '',
              category TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '',
              description TEXT NOT NULL DEFAULT '', support_context TEXT NOT NULL DEFAULT '{}',
              status TEXT NOT NULL DEFAULT 'open',
              assigned_to TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL, closed_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_ticket_chat_status ON tickets(chat_id,status,updated_at);
            CREATE INDEX IF NOT EXISTS idx_ticket_status ON tickets(status,updated_at);
            CREATE TABLE IF NOT EXISTS messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
              sender_role TEXT NOT NULL, sender_id TEXT NOT NULL DEFAULT '',
              message_type TEXT NOT NULL DEFAULT 'text', text TEXT NOT NULL DEFAULT '',
              file_id TEXT NOT NULL DEFAULT '', source_message_id TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_message_ticket ON messages(ticket_id,id);
            CREATE TABLE IF NOT EXISTS bot_state (
              chat_id TEXT PRIMARY KEY, state TEXT NOT NULL,
              data TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS customer_contexts (
              chat_id TEXT PRIMARY KEY, context_json TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (
              key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            """)

    def save_user(self, chat_id, user):
        chat_id = str(chat_id)
        timestamp = now_iso()
        with self._db() as db:
            db.execute("""INSERT INTO users(chat_id,username,first_name,last_name,first_seen,last_seen)
                VALUES(?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET
                username=excluded.username, first_name=excluded.first_name,
                last_name=excluded.last_name, last_seen=excluded.last_seen""",
                (chat_id, str(user.get("username") or ""), str(user.get("first_name") or ""),
                 str(user.get("last_name") or ""), timestamp, timestamp))

    def save_customer_context(self, chat_id, context_json):
        import json
        with self._db() as db:
            db.execute("""INSERT INTO customer_contexts(chat_id,context_json,updated_at) VALUES(?,?,?)
              ON CONFLICT(chat_id) DO UPDATE SET context_json=excluded.context_json,updated_at=excluded.updated_at""",
              (str(chat_id), json.dumps(context_json, ensure_ascii=False), now_iso()))

    def get_customer_context(self, chat_id):
        import json
        with self._db() as db:
            row = db.execute("SELECT context_json FROM customer_contexts WHERE chat_id=?", (str(chat_id),)).fetchone()
        if not row:
            return {}
        try:
            value = json.loads(row["context_json"])
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    def clear_customer_context(self, chat_id):
        with self._db() as db:
            db.execute("DELETE FROM customer_contexts WHERE chat_id=?", (str(chat_id),))

    def set_state(self, chat_id, state, data=None):
        import json
        with self._db() as db:
            db.execute("""INSERT INTO bot_state(chat_id,state,data,updated_at) VALUES(?,?,?,?)
              ON CONFLICT(chat_id) DO UPDATE SET state=excluded.state,data=excluded.data,updated_at=excluded.updated_at""",
              (str(chat_id), state, json.dumps(data or {}, ensure_ascii=False), now_iso()))

    def get_state(self, chat_id):
        import json
        with self._db() as db:
            row = db.execute("SELECT state,data FROM bot_state WHERE chat_id=?", (str(chat_id),)).fetchone()
        if not row:
            return "", {}
        try:
            return row["state"], json.loads(row["data"] or "{}")
        except ValueError:
            return "", {}

    def clear_state(self, chat_id):
        with self._db() as db:
            db.execute("DELETE FROM bot_state WHERE chat_id=?", (str(chat_id),))

    def create_ticket(self, chat_id, user, category, subject, description, support_context=None):
        timestamp = now_iso()
        with self._db() as db:
            import json
            cur = db.execute("INSERT INTO tickets(code,chat_id,username,first_name,category,subject,description,support_context,status,created_at,updated_at) VALUES('PENDING',?,?,?,?,?,?,?, 'open',?,?)",
                (str(chat_id), str(user.get("username") or ""), str(user.get("first_name") or ""),
                 category, subject, description, json.dumps(support_context or {}, ensure_ascii=False), timestamp, timestamp))
            ticket_id = cur.lastrowid
            code = "ALM-{:06d}".format(ticket_id)
            db.execute("UPDATE tickets SET code=? WHERE id=?", (code, ticket_id))
            db.execute("INSERT INTO messages(ticket_id,sender_role,sender_id,message_type,text,created_at) VALUES(?,?,?,?,?,?)",
                (ticket_id, "customer", str(chat_id), "text", description, timestamp))
            return code

    def add_message(self, code, sender_role, sender_id, message_type="text", text="", file_id="", source_message_id=""):
        timestamp = now_iso()
        with self._db() as db:
            row = db.execute("SELECT id,chat_id,status FROM tickets WHERE code=?", (code,)).fetchone()
            if not row:
                return None
            db.execute("INSERT INTO messages(ticket_id,sender_role,sender_id,message_type,text,file_id,source_message_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (row["id"], sender_role, str(sender_id), message_type, text, file_id, str(source_message_id), timestamp))
            db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (timestamp, row["id"]))
            return dict(row)

    def get_ticket(self, code):
        with self._db() as db:
            row = db.execute("SELECT * FROM tickets WHERE code=?", (code,)).fetchone()
            if not row:
                return None
            data = dict(row)
            try:
                import json
                data["support_context"] = json.loads(data.get("support_context") or "{}")
            except ValueError:
                data["support_context"] = {}
            data["messages"] = [dict(x) for x in db.execute("SELECT * FROM messages WHERE ticket_id=? ORDER BY id", (row["id"],)).fetchall()]
            return data

    def latest_open_ticket(self, chat_id):
        with self._db() as db:
            row = db.execute("SELECT * FROM tickets WHERE chat_id=? AND status='open' ORDER BY updated_at DESC LIMIT 1", (str(chat_id),)).fetchone()
            return dict(row) if row else None

    def customer_tickets(self, chat_id, limit=10):
        with self._db() as db:
            return [dict(x) for x in db.execute("SELECT * FROM tickets WHERE chat_id=? ORDER BY id DESC LIMIT ?", (str(chat_id), int(limit))).fetchall()]

    def list_open_tickets(self, limit=20):
        with self._db() as db:
            return [dict(x) for x in db.execute("SELECT * FROM tickets WHERE status='open' ORDER BY updated_at ASC LIMIT ?", (int(limit),)).fetchall()]

    def close_ticket(self, code, assigned_to=""):
        timestamp = now_iso()
        with self._db() as db:
            cur = db.execute("UPDATE tickets SET status='closed',assigned_to=?,closed_at=?,updated_at=? WHERE code=? AND status='open'",
                (str(assigned_to), timestamp, timestamp, code))
            return cur.rowcount > 0

    def set_assignee(self, code, staff_id):
        with self._db() as db:
            cur = db.execute("UPDATE tickets SET assigned_to=?,updated_at=? WHERE code=? AND status='open'",
                (str(staff_id), now_iso(), code))
            return cur.rowcount > 0

    def save_update_offset(self, update_id):
        with self._db() as db:
            db.execute("INSERT INTO meta(key,value) VALUES('last_update_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(int(update_id)),))

    def get_update_offset(self):
        with self._db() as db:
            row = db.execute("SELECT value FROM meta WHERE key='last_update_id'").fetchone()
        return int(row["value"]) + 1 if row else None
