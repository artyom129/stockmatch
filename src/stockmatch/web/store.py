"""SQLite storage for runs, remembered matches and rejected suggestions."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ..models import Source
from ..readers import read_source
from ..reconcile import Options, reconcile
from ..report import to_json
from ..tables import InputError

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    label TEXT NOT NULL,
    files TEXT NOT NULL,
    options TEXT NOT NULL,
    result TEXT
);
CREATE TABLE IF NOT EXISTS aliases (
    source TEXT NOT NULL,
    ext_key TEXT NOT NULL,
    product_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, ext_key)
);
CREATE TABLE IF NOT EXISTS rejections (
    source TEXT NOT NULL,
    ext_key TEXT NOT NULL,
    product_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, ext_key, product_key)
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, data_dir: Path, db_path: str | None = None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = db_path or str(self.data_dir / "stockmatch.db")
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    # --- runs ---------------------------------------------------------------

    def run_dir(self, run_id: int) -> Path:
        return self.data_dir / "runs" / str(run_id)

    def create_run(self, label: str, uploads: dict[Source, tuple[str, bytes]],
                   options: dict) -> int:
        """Save uploaded files, reconcile them and store the result.

        On a bad file the run is removed again and InputError goes to the caller.
        """
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO runs (created_at, label, files, options) VALUES (?, ?, ?, ?)",
                (_now(), label, "{}", json.dumps(options, ensure_ascii=False)))
            run_id = cur.lastrowid
            self._db.commit()
        folder = self.run_dir(run_id)
        folder.mkdir(parents=True, exist_ok=True)
        files = {}
        for source, (filename, data) in uploads.items():
            suffix = Path(filename).suffix.lower() or ".csv"
            stored = folder / f"{source.value}{suffix}"
            stored.write_bytes(data)
            files[source.value] = {"name": Path(filename).name, "path": stored.name}
        with self._lock:
            self._db.execute("UPDATE runs SET files = ? WHERE id = ?",
                             (json.dumps(files, ensure_ascii=False), run_id))
            self._db.commit()
        try:
            self.execute(run_id)
        except InputError:
            self.delete_run(run_id)
            raise
        return run_id

    def execute(self, run_id: int) -> dict:
        run = self.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        folder = self.run_dir(run_id)
        rows = {}
        for source_name, info in run["files"].items():
            source = Source(source_name)
            path = folder / info["path"]
            try:
                rows[source] = read_source(path, source, path.read_bytes())
            except InputError as exc:
                # Name the file the way the user uploaded it, not our stored copy.
                raise InputError(str(exc).replace(info["path"], info["name"])) from exc
        onec = rows.pop(Source.ONEC)
        result = reconcile(onec, rows, self.options_for(run["options"]))
        data = to_json(result)
        data["warehouse_map"] = {s.value: w for s, w in result.warehouse_map.items()}
        with self._lock:
            self._db.execute("UPDATE runs SET result = ? WHERE id = ?",
                             (json.dumps(data, ensure_ascii=False), run_id))
            self._db.commit()
        return data

    def options_for(self, raw: dict) -> Options:
        return Options(
            tolerance_units=Decimal(str(raw.get("tolerance_units", 0))),
            tolerance_pct=Decimal(str(raw.get("tolerance_pct", 0))),
            include_reserved=raw.get("include_reserved", True),
            include_in_transit=raw.get("include_in_transit", True),
            warehouse_map={Source(k): v for k, v in raw.get("warehouse_map", {}).items()},
            aliases=self.aliases(),
            rejections=self.rejections(),
        )

    def get_run(self, run_id: int) -> dict | None:
        row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"], "created_at": row["created_at"], "label": row["label"],
            "files": json.loads(row["files"]), "options": json.loads(row["options"]),
            "result": json.loads(row["result"]) if row["result"] else None,
        }

    def list_runs(self, limit: int = 20) -> list[dict]:
        rows = self._db.execute(
            "SELECT id FROM runs WHERE result IS NOT NULL ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return [self.get_run(r["id"]) for r in rows]

    def delete_run(self, run_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            self._db.commit()
        shutil.rmtree(self.run_dir(run_id), ignore_errors=True)

    # --- decisions ----------------------------------------------------------

    def aliases(self) -> dict[tuple[str, str], str]:
        rows = self._db.execute("SELECT source, ext_key, product_key FROM aliases").fetchall()
        return {(r["source"], r["ext_key"]): r["product_key"] for r in rows}

    def rejections(self) -> set[tuple[str, str, str]]:
        rows = self._db.execute("SELECT source, ext_key, product_key FROM rejections").fetchall()
        return {(r["source"], r["ext_key"], r["product_key"]) for r in rows}

    def remember(self, source: str, ext_key: str, product_key: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO aliases VALUES (?, ?, ?, ?)",
                (source, ext_key, product_key, _now()))
            self._db.execute(
                "DELETE FROM rejections WHERE source = ? AND ext_key = ? AND product_key = ?",
                (source, ext_key, product_key))
            self._db.commit()

    def reject(self, source: str, ext_key: str, product_key: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO rejections VALUES (?, ?, ?, ?)",
                (source, ext_key, product_key, _now()))
            self._db.commit()

    def counts(self) -> dict[str, int]:
        return {
            "aliases": self._db.execute("SELECT COUNT(*) FROM aliases").fetchone()[0],
            "rejections": self._db.execute("SELECT COUNT(*) FROM rejections").fetchone()[0],
        }
