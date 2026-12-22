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
            CREATE UNIQUE INDEX IF NOT EXISTS single_worker ON tasks(claimed) WHERE claimed=1;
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

    def status(self) -> list[dict]:
        return [dict(row) for row in self.db.execute("SELECT * FROM tasks ORDER BY issue")]

    def task(self, issue: int):
        return self.db.execute("SELECT * FROM tasks WHERE issue=?", (issue,)).fetchone()

    def claim(self, issue: int) -> bool:
        if type(issue) is not int or issue < 1:
            raise ValueError("Expected a positive GitHub issue number")
        with self.db:
            result = self.db.execute("""
                INSERT OR IGNORE INTO tasks(issue, phase, claimed)
                SELECT ?, 'planning', 1 FROM project WHERE paused=0
                ON CONFLICT(issue) DO UPDATE SET phase='planning', claimed=1,
                    attempt=attempt+1, updated=CURRENT_TIMESTAMP, error=NULL
                WHERE tasks.phase IN ('waiting','budget','paused') AND tasks.claimed=0
                    AND tasks.base IS NULL AND NOT EXISTS(SELECT 1 FROM tasks WHERE claimed=1)
            """, (issue,))
            return result.rowcount == 1

    def claim_preview(self) -> int:
        """Local run IDs are negative and share the same single-worker constraint."""
        with self.db:
            row = self.db.execute("""
                INSERT OR IGNORE INTO tasks(issue, phase, claimed)
                SELECT coalesce((SELECT min(issue) FROM tasks WHERE issue<0), 0)-1,
                       'planning', 1 FROM project WHERE paused=0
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
