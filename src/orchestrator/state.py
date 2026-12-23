import json
import sqlite3
from pathlib import Path


class State:
    """One local database per target. Interrupted claims require reconciliation."""

    def __init__(self, path: Path, repository: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS project (
                id INTEGER PRIMARY KEY CHECK(id=1), repository TEXT, paused INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS tasks (
                issue INTEGER PRIMARY KEY, phase TEXT NOT NULL, claimed INTEGER DEFAULT 0,
                attempt INTEGER DEFAULT 1, branch TEXT, base TEXT, head TEXT, pr INTEGER,
                reviewed TEXT, error TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP
            );
            DROP INDEX IF EXISTS single_worker;
            CREATE TABLE IF NOT EXISTS jobs (
                issue INTEGER PRIMARY KEY, files TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, issue INTEGER, event TEXT, session TEXT, sha TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP
            );
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO project(id, repository) VALUES(1, ?)",
                            (repository.lower(),))
        if self.db.execute("SELECT repository FROM project").fetchone()[0] != repository.lower():
            self.db.close()
            raise ValueError("Database belongs to a different repository")

    @property
    def paused(self) -> bool:
        return bool(self.db.execute("SELECT paused FROM project").fetchone()[0])

    def pause(self, value: bool):
        with self.db:
            self.db.execute("UPDATE project SET paused=?", (value,))

    def status(self, *, include_chat: bool = False) -> list[dict]:
        return [dict(row) for row in self.db.execute("SELECT * FROM tasks ORDER BY issue")
                if include_chat or row["issue"] != 0]

    def claim_chat(self):
        """Task zero reserves the worker while the dashboard architect is active."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.paused or self.active_count():
                raise RuntimeError("Project paused or a worker is busy")
            self.db.execute("""INSERT INTO tasks(issue, phase, claimed) VALUES(0, 'architect', 1)
                ON CONFLICT(issue) DO UPDATE SET phase='architect', claimed=1, attempt=attempt+1""")

    def save_chat(self, chat: dict):
        with self.db:
            self.db.execute("""INSERT INTO jobs(issue, files, data) VALUES(0, '[]', ?)
                ON CONFLICT(issue) DO UPDATE SET data=excluded.data""", (json.dumps(chat),))

    def task(self, issue: int):
        return self.db.execute("SELECT * FROM tasks WHERE issue=?", (issue,)).fetchone()

    def checkpoint(self, issue: int) -> dict:
        row = self.db.execute("SELECT data FROM jobs WHERE issue=?", (issue,)).fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, issue: int, data: dict):
        with self.db:
            changed = self.db.execute("UPDATE jobs SET data=? WHERE issue=?", (json.dumps(data), issue))
            if not changed.rowcount:
                raise ValueError("Missing job enrollment")

    def files(self, issue: int) -> tuple[str, ...]:
        row = self.db.execute("SELECT files FROM jobs WHERE issue=?", (issue,)).fetchone()
        return tuple(json.loads(row[0])) if row else ()

    def enqueue(self, number: int, paths: tuple[str, ...], data: dict, *, phase: str = "queued"):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO jobs(issue,files,data) VALUES(?,?,?)",
                            (number, json.dumps(paths), json.dumps(data)))
            if self.files(number) != paths:
                raise ValueError("Queued issue scope changed")
            self.db.execute("INSERT OR IGNORE INTO tasks(issue,phase) VALUES(?, ?)", (number, phase))

    def active_count(self) -> int:
        return self.db.execute("SELECT count(*) FROM tasks WHERE claimed=1").fetchone()[0]

    def check_dependencies(self, number: int, dependencies: list[int]):
        pending = list(dependencies)
        seen = set()
        while pending:
            dep = pending.pop()
            if dep == number:
                raise ValueError("Cyclic issue dependencies")
            if dep not in seen:
                seen.add(dep)
                pending.extend(self.checkpoint(dep).get("spec", {}).get("dependencies", []))

    def claim(self, issue: int, paths: tuple[str, ...] = (), *, limit: int = 1,
              resume: bool = False) -> bool:
        if type(issue) is not int or issue < 1:
            raise ValueError("Expected a positive GitHub issue number")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.task(issue)
            if self.paused or self.active_count() >= limit or (row and row["claimed"]):
                return False
            if row and not resume and (row["phase"] not in ("waiting", "budget", "paused")
                                       or row["base"] is not None):
                return False
            if row and row["phase"] in ("done", "blocked"):
                return False
            if row and self.files(issue) and paths != self.files(issue):
                raise ValueError("File scope changed during recovery")
            for other in self.db.execute("SELECT issue FROM tasks WHERE claimed=1"):
                if overlap(paths, self.files(other[0])):
                    return False
            self.db.execute("INSERT OR IGNORE INTO jobs(issue, files) VALUES(?, ?)",
                            (issue, json.dumps(paths)))
            self.db.execute("""
                INSERT INTO tasks(issue, phase, claimed) VALUES(?, 'planning', 1)
                ON CONFLICT(issue) DO UPDATE SET claimed=1, attempt=attempt+1,
                    updated=CURRENT_TIMESTAMP, error=NULL
            """, (issue,))
            return True

    def claim_preview(self) -> int:
        """Local run IDs are negative and share the same single-worker constraint."""
        with self.db:
            row = self.db.execute("""
                INSERT OR IGNORE INTO tasks(issue, phase, claimed)
                SELECT coalesce((SELECT min(issue) FROM tasks WHERE issue<0), 0)-1,
                       'planning', 1 FROM project WHERE paused=0 AND
                       NOT EXISTS(SELECT 1 FROM tasks WHERE claimed=1)
                RETURNING issue
            """).fetchone()
            if not row:
                raise RuntimeError("Project paused or a worker already has a claim")
            return row[0]

    def record(self, issue: int, phase: str, *, release: bool = False,
               session: str | None = None, **fields):
        if not fields.keys() <= {"branch", "base", "head", "pr", "reviewed", "error"}:
            raise ValueError("Unknown task field")
        updates = "".join(f", {key}=?" for key in fields)
        with self.db:
            changed = self.db.execute(
                f"UPDATE tasks SET phase=?, claimed=?, updated=CURRENT_TIMESTAMP{updates} "
                "WHERE issue=?", (phase, int(not release), *fields.values(), issue))
            if not changed.rowcount:
                raise ValueError("Unknown issue")
            self.db.execute("INSERT INTO events(issue,event,session,sha) "
                            "SELECT issue,?,?,head FROM tasks WHERE issue=?", (phase, session, issue))


def overlap(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    if not left or not right:
        return True
    for a in left:
        for b in right:
            x, y = a.casefold() + "/", b.casefold() + "/"
            if x.startswith(y) or y.startswith(x):
                return True
    return False
