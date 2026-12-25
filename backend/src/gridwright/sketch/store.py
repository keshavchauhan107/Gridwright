"""Persistence of sketch imports: jobs, files, IR revisions and planner corrections (step 6).

``SketchStore`` is the port; ``FileSketchStore`` keeps everything in a folder next to the ``.nahb`` workspace
(or in memory), ``gridwright.store.postgres_sketches.PostgresSketchStore`` in the tables ``sketch_job``,
``sketch_file``, ``sketch_revision`` and ``sketch_correction`` (migration 0004).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from gridwright.core.errors import NotFoundError
from gridwright.sketch.ir import SketchIR


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class JobStatus(StrEnum):
    UPLOADED = "uploaded"
    PREPROCESSING = "preprocessing"
    RECOGNISING = "recognising"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    FAILED = "failed"

    @property
    def working(self) -> bool:
        return self in (JobStatus.UPLOADED, JobStatus.PREPROCESSING, JobStatus.RECOGNISING)


class SketchJob(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    status: JobStatus = JobStatus.UPLOADED
    file_name: str = "sketch"
    media_type: str
    size: int
    sha256: str
    page: int = 1
    pages: int = 1
    attachment_id: str | None = None
    substation_code: str | None = None
    feeder_name: str | None = None
    voltage_kv: float | None = None
    feeder_code: str | None = Field(default=None, description="Feeder created on approval")
    actor: str = "user"
    thread_id: str | None = None
    error: str | None = None
    detector: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    timings: dict[str, float] = Field(default_factory=dict)
    revision: int = Field(default=0, description="Latest IR revision")
    review_policy: dict[str, Any] | None = Field(default=None, description="Recorded at approval")
    created_at: dt.datetime = Field(default_factory=_now)
    updated_at: dt.datetime = Field(default_factory=_now)


class SketchRevision(BaseModel):
    job_id: str
    number: int
    ir: SketchIR
    created_by: str = "system"  # system | user
    summary: dict[str, Any] = Field(default_factory=dict)
    created_at: dt.datetime = Field(default_factory=_now)


class CorrectionRecord(BaseModel):
    id: int = 0
    job_id: str
    revision: int = Field(description="Revision the corrections produced")
    corrections: list[dict[str, Any]]
    actor: str = "user"
    created_at: dt.datetime = Field(default_factory=_now)


class SketchStore(Protocol):
    async def save_job(self, job: SketchJob) -> SketchJob: ...

    async def get_job(self, job_id: str) -> SketchJob: ...

    async def list_jobs(self, limit: int = 50) -> list[SketchJob]: ...

    async def find_job(self, sha256: str, page: int) -> SketchJob | None:
        """The latest job for the same file and page that has not failed or been rejected."""
        ...

    async def put_file(self, job_id: str, kind: str, media_type: str, data: bytes) -> None: ...

    async def get_file(self, job_id: str, kind: str) -> tuple[str, bytes]: ...

    async def add_revision(self, revision: SketchRevision) -> None: ...

    async def get_revision(self, job_id: str, number: int | None = None) -> SketchRevision: ...

    async def add_corrections(self, record: CorrectionRecord) -> CorrectionRecord: ...

    async def corrections(self, job_id: str) -> list[CorrectionRecord]: ...


class FileSketchStore:
    """Jobs in ``root/<job id>/`` (job.json, files, revisions, corrections.jsonl); in memory when ``root`` is None."""

    def __init__(self, root: Path | None) -> None:
        self.root = root
        self.jobs: dict[str, SketchJob] = {}
        self.files: dict[tuple[str, str], tuple[str, bytes]] = {}
        self.revisions: dict[tuple[str, int], SketchRevision] = {}
        self.records: dict[str, list[CorrectionRecord]] = {}
        self._loaded = root is None
        self._lock = asyncio.Lock()

    def _dir(self, job_id: str) -> Path:
        if not (len(job_id) == 32 and job_id.isalnum()):
            raise NotFoundError(f"Sketch {job_id!r} does not exist")
        assert self.root is not None
        return self.root / job_id

    async def _load(self) -> None:
        if self._loaded or self.root is None:
            return
        root = self.root

        def read() -> list[SketchJob]:
            if not root.is_dir():
                return []
            return [
                SketchJob.model_validate_json(p.read_text(encoding="utf-8")) for p in root.glob("*/job.json")
            ]

        for job in await asyncio.to_thread(read):
            self.jobs[job.id] = job
        self._loaded = True

    async def _write(self, path: Path, data: bytes) -> None:
        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)

        await asyncio.to_thread(write)

    async def save_job(self, job: SketchJob) -> SketchJob:
        await self._load()
        job = job.model_copy(update={"updated_at": _now()})
        self.jobs[job.id] = job
        if self.root is not None:
            await self._write(self._dir(job.id) / "job.json", job.model_dump_json(indent=1).encode())
        return job

    async def get_job(self, job_id: str) -> SketchJob:
        await self._load()
        job = self.jobs.get(job_id)
        if job is None:
            raise NotFoundError(f"Sketch {job_id!r} does not exist")
        return job

    async def list_jobs(self, limit: int = 50) -> list[SketchJob]:
        await self._load()
        return sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)[:limit]

    async def find_job(self, sha256: str, page: int) -> SketchJob | None:
        await self._load()
        candidates = [
            j
            for j in self.jobs.values()
            if j.sha256 == sha256
            and j.page == page
            and j.status not in (JobStatus.FAILED, JobStatus.REJECTED)
        ]
        return max(candidates, key=lambda j: j.created_at, default=None)

    async def put_file(self, job_id: str, kind: str, media_type: str, data: bytes) -> None:
        self.files[(job_id, kind)] = (media_type, data)
        if self.root is not None:
            folder = self._dir(job_id) / "files"
            await self._write(folder / f"{kind}.bin", data)
            await self._write(folder / f"{kind}.type", media_type.encode())

    async def get_file(self, job_id: str, kind: str) -> tuple[str, bytes]:
        if (job_id, kind) in self.files:
            return self.files[(job_id, kind)]
        if self.root is not None and kind.isalnum():
            folder = self._dir(job_id) / "files"

            def read() -> tuple[str, bytes] | None:
                data, meta = folder / f"{kind}.bin", folder / f"{kind}.type"
                if not data.is_file():
                    return None
                return meta.read_text(encoding="utf-8"), data.read_bytes()

            found = await asyncio.to_thread(read)
            if found is not None:
                self.files[(job_id, kind)] = found
                return found
        raise NotFoundError(f"Sketch {job_id!r} has no {kind} file")

    async def add_revision(self, revision: SketchRevision) -> None:
        self.revisions[(revision.job_id, revision.number)] = revision
        if self.root is not None:
            path = self._dir(revision.job_id) / "revisions" / f"{revision.number}.json"
            await self._write(path, revision.model_dump_json().encode())

    async def get_revision(self, job_id: str, number: int | None = None) -> SketchRevision:
        if number is None:
            number = (await self.get_job(job_id)).revision
        if (job_id, number) in self.revisions:
            return self.revisions[(job_id, number)]
        if self.root is not None:
            path = self._dir(job_id) / "revisions" / f"{number}.json"

            def read() -> str | None:
                return path.read_text(encoding="utf-8") if path.is_file() else None

            text = await asyncio.to_thread(read)
            if text is not None:
                revision = SketchRevision.model_validate_json(text)
                self.revisions[(job_id, number)] = revision
                return revision
        raise NotFoundError(f"Sketch {job_id!r} has no revision {number}")

    async def add_corrections(self, record: CorrectionRecord) -> CorrectionRecord:
        async with self._lock:
            existing = await self.corrections(record.job_id)
            record = record.model_copy(update={"id": len(existing) + 1})
            self.records.setdefault(record.job_id, existing).append(record)
            if self.root is not None:
                path = self._dir(record.job_id) / "corrections.jsonl"
                lines = "".join(r.model_dump_json() + "\n" for r in self.records[record.job_id])
                await self._write(path, lines.encode())
        return record

    async def corrections(self, job_id: str) -> list[CorrectionRecord]:
        if job_id in self.records:
            return list(self.records[job_id])
        if self.root is not None:
            path = self._dir(job_id) / "corrections.jsonl"

            def read() -> list[CorrectionRecord]:
                if not path.is_file():
                    return []
                return [
                    CorrectionRecord.model_validate(json.loads(line))
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]

            self.records[job_id] = await asyncio.to_thread(read)
            return list(self.records[job_id])
        return []
