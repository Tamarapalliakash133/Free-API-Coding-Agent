"""SQLite persistence: projects, events and per-model usage. Survives restarts."""
import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY AUTOINCREMENT, description TEXT NOT NULL,
  status TEXT NOT NULL, stage TEXT NOT NULL, state TEXT NOT NULL,
  resume_at REAL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL,
  ts REAL NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage(model_id TEXT NOT NULL, ts REAL NOT NULL, tokens INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS usage_idx ON usage(model_id, ts);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL,
  ts REAL NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_project_idx ON messages(project_id, id);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)

    def _run(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock, self._db:
            return self._db.execute(sql, args).fetchall()

    def create_project(self, description: str) -> int:
        now = time.time()
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO projects(description,status,stage,state,created,updated) VALUES(?,?,?,?,?,?)",
                (description, "queued", "plan", "{}", now, now),
            )
            return cur.lastrowid

    @staticmethod
    def _project(row: sqlite3.Row) -> dict:
        return {**dict(row), "state": json.loads(row["state"])}

    def get_project(self, pid: int) -> dict | None:
        rows = self._run("SELECT * FROM projects WHERE id=?", (pid,))
        return self._project(rows[0]) if rows else None

    def list_projects(self) -> list[dict]:
        return [self._project(r) for r in self._run("SELECT * FROM projects ORDER BY id DESC")]

    def claim_next(self) -> dict | None:
        """Atomically reserve one ready job for a worker.

        A select-then-update worker loop races as soon as more than one worker is
        enabled.  Keeping the reservation inside SQLite's transaction makes the
        queue safe for multiple asyncio workers in this process.
        """
        now = time.time()
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT id FROM projects WHERE status='queued' OR "
                "(status='paused' AND COALESCE(resume_at, 0) <= ?) "
                "ORDER BY created ASC LIMIT 1", (now,)
            ).fetchone()
            if not row:
                return None
            changed = self._db.execute(
                "UPDATE projects SET status='running', resume_at=NULL, updated=? "
                "WHERE id=? AND (status='queued' OR (status='paused' AND COALESCE(resume_at, 0) <= ?))",
                (now, row["id"], now),
            ).rowcount
            if not changed:
                return None
            claimed = self._db.execute("SELECT * FROM projects WHERE id=?", (row["id"],)).fetchone()
            return self._project(claimed)

    def update_project(self, pid: int, **fields) -> None:
        if "state" in fields:
            fields["state"] = json.dumps(fields["state"])
        fields["updated"] = time.time()
        columns = ",".join(f"{name}=?" for name in fields)
        self._run(f"UPDATE projects SET {columns} WHERE id=?", (*fields.values(), pid))

    def delete_project(self, pid: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM events WHERE project_id=?", (pid,))
            self._db.execute("DELETE FROM messages WHERE project_id=?", (pid,))
            self._db.execute("DELETE FROM projects WHERE id=?", (pid,))

    def recover_interrupted(self) -> int:
        """Reset any jobs left in 'running' state after an unclean server stop."""
        now = time.time()
        with self._lock, self._db:
            rows = self._db.execute("SELECT id FROM projects WHERE status='running'").fetchall()
            for row in rows:
                self._db.execute(
                    "UPDATE projects SET status='queued', resume_at=NULL, updated=? WHERE id=?",
                    (now, row["id"]),
                )
                self._db.execute(
                    "INSERT INTO events(project_id,ts,kind,message) VALUES(?,?,?,?)",
                    (row["id"], now, "worker", "server restarted; re-queued interrupted job"),
                )
            return len(rows)

    def add_event(self, pid: int, kind: str, message: str) -> None:
        self._run("INSERT INTO events(project_id,ts,kind,message) VALUES(?,?,?,?)",
                  (pid, time.time(), kind, message))

    def events(self, pid: int, limit: int = 300) -> list[dict]:
        rows = self._run("SELECT * FROM events WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, limit))
        return [dict(r) for r in rows][::-1]

    def add_message(self, pid: int, role: str, content: str, kind: str = "chat") -> None:
        self._run("INSERT INTO messages(project_id,ts,role,kind,content) VALUES(?,?,?,?,?)",
                  (pid, time.time(), role, kind, content))

    def messages(self, pid: int, limit: int = 100) -> list[dict]:
        rows = self._run("SELECT * FROM messages WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, limit))
        return [dict(r) for r in rows][::-1]

    def add_usage(self, model_id: str, tokens: int) -> None:
        self._run("INSERT INTO usage VALUES(?,?,?)", (model_id, time.time(), tokens))

    def add_usage_tokens(self, model_id: str, tokens: int) -> None:
        """Add output tokens to the latest request without counting a new one."""
        self._run("UPDATE usage SET tokens=tokens+? WHERE rowid="
                  "(SELECT MAX(rowid) FROM usage WHERE model_id=?)", (tokens, model_id))

    def usage_since(self, model_id: str, since: float) -> list[tuple[float, int]]:
        rows = self._run("SELECT ts,tokens FROM usage WHERE model_id=? AND ts>? ORDER BY ts", (model_id, since))
        return [(r["ts"], r["tokens"]) for r in rows]
