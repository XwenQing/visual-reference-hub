from __future__ import annotations
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from .state_machine import transition


def atomic_json(path, data, mode=None):
    atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode=mode)


def atomic_text(path, text, mode=None, encoding='utf-8'):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding) as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None and os.name != 'nt':
            os.chmod(tmp, mode)
        os.replace(tmp, path)
        if hasattr(os, "O_DIRECTORY"):
            directory_fd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def append_jsonl(path, data):
    # Advisory cross-process lock, then atomic replacement; readers never see a partial line.
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + ".lock"):
        previous = path.read_text(encoding="utf-8") if path.exists() else ""
        atomic_text(path, previous + json.dumps(data, ensure_ascii=False) + "\n")


class FileLock:
    def __init__(self, path):
        self.path = Path(path)
    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.stream.seek(0)
                self.stream.write(b"0")
                self.stream.flush()
                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError):
            self.stream.close()
            raise RuntimeError("Another process holds " + str(self.path))
        return self
    def __exit__(self, *args):
        self.stream.close()


class Storage:
    def __init__(self, data_dir):
        self.root = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.root / "pipeline.db"), timeout=15)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript('''CREATE TABLE IF NOT EXISTS candidates(id TEXT PRIMARY KEY, run_id TEXT, source_url TEXT, state TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS url_history ON candidates(source_url);
        CREATE TABLE IF NOT EXISTS scorecards(id TEXT PRIMARY KEY, payload TEXT);
        CREATE TABLE IF NOT EXISTS manifests(id TEXT PRIMARY KEY, payload TEXT);''')

    def save_candidate(self, candidate):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT state FROM candidates WHERE id=?", (candidate["candidate_id"],)).fetchone()
            if not row and candidate["state"] != "candidate":
                from .state_machine import InvalidStateTransitionError
                raise InvalidStateTransitionError("New records must start as candidate")
            if row and row[0] != candidate["state"]:
                transition(row[0], candidate["state"])
            self.db.execute("INSERT OR REPLACE INTO candidates VALUES (?,?,?,?,?)", (candidate["candidate_id"], candidate["run_id"], candidate["source_url"], candidate["state"], json.dumps(candidate)))

    def candidates(self, run_id=None):
        sql, args = ("SELECT payload FROM candidates WHERE run_id=?", (run_id,)) if run_id else ("SELECT payload FROM candidates", ())
        return [json.loads(r[0]) for r in self.db.execute(sql, args)]

    def scorecards(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM scorecards")]

    def url_history(self, url):
        return [r[0] for r in self.db.execute("SELECT id FROM candidates WHERE source_url=?", (url,))] if url else []

    def save_record(self, table, key, record):
        if table not in ("scorecards", "manifests"):
            raise ValueError("Unknown table")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO " + table + " VALUES (?,?)", (key, json.dumps(record)))

    def close(self):
        self.db.close()
