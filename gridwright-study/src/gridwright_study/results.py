"""Result store: one folder per study under ``GRIDWRIGHT_STUDY_RESULTS_DIR`` plus a SQLite index.

    <results>/<study_id>/request.json    the request (network included), for replay
    <results>/<study_id>/result.json     StudyResult
    <results>/<study_id>/status.json     {status, progress, error} while queued/running
    <results>/<study_id>/overlays/<name>@<level>.json
    <results>/<study_id>/tables/<kind>@<level>.json.gz   a row per element (core/tables.py)
    <results>/<study_id>/feeder.dss      the compiled script
    <results>/index.sqlite              study_run(id, feeder, types, status, created, finished, summary)

Several worker processes write here; each writes only its own study folder, and the index uses SQLite locking.
"""

from __future__ import annotations

import gzip
import json
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from gridwright_study.errors import InvalidRequest, NotFound

_SAFE_ID = set("abcdefghijklmnopqrstuvwxyz0123456789_")


def new_study_id() -> str:
    return time.strftime("st_%Y%m%d_%H%M%S_") + secrets.token_hex(3)


class ResultStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(self._db()) as db, db:
            db.execute("""create table if not exists study_run (
                id text primary key, feeder text, types text, status text, created real, finished real,
                summary text, request_id text)""")
            db.execute("create index if not exists study_run_feeder on study_run(feeder, created)")

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.root / "index.sqlite", timeout=30)

    def folder(self, study_id: str) -> Path:
        if not study_id or set(study_id) - _SAFE_ID:
            raise NotFound(f"No study {study_id!r}")
        return self.root / study_id

    @staticmethod
    def _write(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(path)

    # ------------------------------------------------------------------ lifecycle
    def create(self, study_id: str, request: dict[str, Any], feeder: str, types: list[str]) -> None:
        self._write(self.folder(study_id) / "request.json", request)
        self.set_status(study_id, "queued")
        with closing(self._db()) as db, db:
            db.execute(
                "insert into study_run values (?,?,?,?,?,?,?,?)",
                (study_id, feeder, ",".join(types), "queued", time.time(), None, None, request.get("request_id")),
            )

    def find_request(self, request_id: str) -> str | None:
        with closing(self._db()) as db:
            row = db.execute(
                "select id from study_run where request_id=? order by created desc limit 1", (request_id,)
            ).fetchone()
        return row[0] if row else None

    def set_status(self, study_id: str, status: str, progress: str | None = None, error: dict | None = None) -> None:
        self._write(
            self.folder(study_id) / "status.json",
            {"study_id": study_id, "status": status, "progress": progress, "error": error, "at": time.time()},
        )
        if status in ("running", "failed"):
            with closing(self._db()) as db, db:
                db.execute(
                    "update study_run set status=?, finished=? where id=?",
                    (status, time.time() if status == "failed" else None, study_id),
                )

    def save(
        self,
        study_id: str,
        result: dict[str, Any],
        overlays: dict[str, dict[str, Any]],
        artifacts: dict[str, str],
        tables: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        folder = self.folder(study_id)
        for key, doc in (tables or {}).items():  # about a tenth of the size compressed
            path = folder / "tables" / f"{key}.json.gz"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress(json.dumps(doc, ensure_ascii=False, default=str).encode(), 5))
        for key, ov in overlays.items():
            self._write(folder / "overlays" / f"{key}.json", ov)
        for name, text in artifacts.items():
            (folder / name).write_text(text, encoding="utf-8")
        self._write(folder / "result.json", result)
        self.set_status(study_id, "done")
        summary = {
            k: result.get("summary", {}).get(k)
            for k in ("min_voltage_pu", "max_voltage_pu", "max_line_loading_pct", "losses_kw", "violations")
        }
        with closing(self._db()) as db, db:
            db.execute(
                "update study_run set status='done', finished=?, summary=? where id=?",
                (time.time(), json.dumps(summary), study_id),
            )

    # ------------------------------------------------------------------ reading
    def status(self, study_id: str) -> dict[str, Any]:
        path = self.folder(study_id) / "status.json"
        if not path.exists():
            raise NotFound(f"No study {study_id!r}")
        return json.loads(path.read_text(encoding="utf-8"))

    def result(self, study_id: str) -> dict[str, Any]:
        path = self.folder(study_id) / "result.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        st = self.status(study_id)
        out = {"study_id": study_id, "status": st["status"], "progress": st.get("progress")}
        if st.get("error"):
            out["error"] = st["error"].get("message")
            out["error_code"] = st["error"].get("error")
            out["error_details"] = st["error"].get("details")
        return out

    def request(self, study_id: str) -> dict[str, Any]:
        path = self.folder(study_id) / "request.json"
        if not path.exists():
            raise NotFound(f"No study {study_id!r}")
        return json.loads(path.read_text(encoding="utf-8"))

    def overlay(self, study_id: str, name: str, level: float | None = None) -> dict[str, Any]:
        folder = self.folder(study_id) / "overlays"
        if not folder.exists():
            raise NotFound(f"Study {study_id} has no overlays (yet)")
        files = sorted(folder.glob(f"{name}@*.json"))
        if not files:
            raise NotFound(f"Study {study_id} has no overlay {name!r}")
        if level is not None:
            want = folder / f"{name}@{level:g}.json"
            if not want.exists():
                raise NotFound(f"Overlay {name!r} has no level {level:g}", [f.stem.split("@")[1] for f in files])
            return json.loads(want.read_text(encoding="utf-8"))
        res = self.result(study_id)
        first = (res.get("levels") or [None])[0]
        pick = folder / f"{name}@{first:g}.json" if first is not None else files[0]
        return json.loads((pick if pick.exists() else files[0]).read_text(encoding="utf-8"))

    def reference(self, compare_with: str) -> dict[str, Any] | None:
        """The stored result a request compares with (``compare_with``); None for the base case."""
        return None if compare_with == "base" else self.result(compare_with)

    def elements(self, study_id: str, kind: str, level: float | None = None, **how: Any) -> dict[str, Any]:
        """Rows of a study's results table: see :func:`gridwright_study.core.tables.query`."""
        from gridwright_study.core.tables import KINDS, missing_tables, query

        if kind not in KINDS:
            raise InvalidRequest(f"kind is one of {', '.join(KINDS)} (got {kind!r})")
        res = self.result(study_id)
        if res.get("status") != "done":
            raise InvalidRequest(f"Study {study_id} is {res.get('status')}: it has no results table")
        have = (res.get("tables") or {}).get("levels") or []
        if not have:
            raise missing_tables(study_id)
        if level is None:
            first = (res.get("levels") or have)[0]
            level = first if first in have else have[0]
        path = self.folder(study_id) / "tables" / f"{kind}@{level:g}.json.gz"
        if not path.exists():
            raise NotFound(f"The results table of {study_id} has no load level {level:g}", {"levels": have})
        doc = json.loads(gzip.decompress(path.read_bytes()))
        return {"study_id": study_id, "feeder": res.get("feeder"), "levels": have, **query(doc, **how)}

    def artifact(self, study_id: str, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise NotFound(f"No artifact {name!r}")
        path = self.folder(study_id) / name
        if not path.is_file():
            raise NotFound(f"No artifact {name!r}")
        return path

    def list(self, feeder: str | None = None, study_type: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql, args = "select id, feeder, types, status, created, finished, summary from study_run", []
        where = []
        if feeder:
            where.append("feeder=?")
            args.append(feeder)
        if study_type:
            where.append("(',' || types || ',') like ?")
            args.append(f"%,{study_type},%")
        if where:
            sql += " where " + " and ".join(where)
        sql += " order by created desc limit ?"
        args.append(limit)
        with closing(self._db()) as db:
            rows = db.execute(sql, args).fetchall()
        return [
            {
                "study_id": r[0],
                "feeder": r[1],
                "study_types": r[2].split(","),
                "status": r[3],
                "created": r[4],
                "finished": r[5],
                "summary": json.loads(r[6]) if r[6] else None,
            }
            for r in rows
        ]

    def delete(self, study_id: str) -> None:
        import shutil

        folder = self.folder(study_id)
        if folder.exists():
            shutil.rmtree(folder)
        with closing(self._db()) as db, db:
            db.execute("delete from study_run where id=?", (study_id,))
