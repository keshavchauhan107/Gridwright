"""Sketch imports in PostgreSQL (tables of migration 0004): jobs, files, IR revisions, corrections."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridwright.core.errors import NotFoundError
from gridwright.db.models import SketchCorrectionRow, SketchFileRow, SketchJobRow, SketchRevisionRow
from gridwright.db.session import transaction
from gridwright.sketch.ir import SketchIR
from gridwright.sketch.store import CorrectionRecord, JobStatus, SketchJob, SketchRevision, _now

_JOB_FIELDS = tuple(SketchJob.model_fields)


def _job(row: SketchJobRow) -> SketchJob:
    return SketchJob.model_validate({f: getattr(row, f) for f in _JOB_FIELDS})


class PostgresSketchStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def save_job(self, job: SketchJob) -> SketchJob:
        job = job.model_copy(update={"updated_at": _now()})
        values = job.model_dump(mode="python")
        values["status"] = job.status.value
        async with transaction(self.sessions) as session:
            row = await session.get(SketchJobRow, job.id)
            if row is None:
                session.add(SketchJobRow(**values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)
        return job

    async def get_job(self, job_id: str) -> SketchJob:
        async with self.sessions() as session:
            row = await session.get(SketchJobRow, job_id)
            if row is None:
                raise NotFoundError(f"Sketch {job_id!r} does not exist")
            return _job(row)

    async def list_jobs(self, limit: int = 50) -> list[SketchJob]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(SketchJobRow).order_by(SketchJobRow.created_at.desc()).limit(limit)
                )
            ).all()
            return [_job(r) for r in rows]

    async def find_job(self, sha256: str, page: int) -> SketchJob | None:
        async with self.sessions() as session:
            row = await session.scalar(
                select(SketchJobRow)
                .where(
                    SketchJobRow.sha256 == sha256,
                    SketchJobRow.page == page,
                    SketchJobRow.status.not_in([JobStatus.FAILED.value, JobStatus.REJECTED.value]),
                )
                .order_by(SketchJobRow.created_at.desc())
                .limit(1)
            )
            return _job(row) if row is not None else None

    async def put_file(self, job_id: str, kind: str, media_type: str, data: bytes) -> None:
        async with transaction(self.sessions) as session:
            row = await session.get(SketchFileRow, (job_id, kind))
            if row is None:
                session.add(SketchFileRow(job_id=job_id, kind=kind, media_type=media_type, data=data))
            else:
                row.media_type, row.data = media_type, data

    async def get_file(self, job_id: str, kind: str) -> tuple[str, bytes]:
        async with self.sessions() as session:
            row = await session.get(SketchFileRow, (job_id, kind))
            if row is None:
                raise NotFoundError(f"Sketch {job_id!r} has no {kind} file")
            return row.media_type, row.data

    async def add_revision(self, revision: SketchRevision) -> None:
        async with transaction(self.sessions) as session:
            session.add(
                SketchRevisionRow(
                    job_id=revision.job_id,
                    number=revision.number,
                    ir=revision.ir.model_dump(mode="json"),
                    created_by=revision.created_by,
                    summary=revision.summary,
                    created_at=revision.created_at,
                )
            )

    async def get_revision(self, job_id: str, number: int | None = None) -> SketchRevision:
        if number is None:
            number = (await self.get_job(job_id)).revision
        async with self.sessions() as session:
            row = await session.get(SketchRevisionRow, (job_id, number))
            if row is None:
                raise NotFoundError(f"Sketch {job_id!r} has no revision {number}")
            return SketchRevision(
                job_id=row.job_id,
                number=row.number,
                ir=SketchIR.model_validate(row.ir),
                created_by=row.created_by,
                summary=row.summary,
                created_at=row.created_at,
            )

    async def add_corrections(self, record: CorrectionRecord) -> CorrectionRecord:
        async with transaction(self.sessions) as session:
            row = SketchCorrectionRow(
                job_id=record.job_id,
                revision=record.revision,
                corrections=record.corrections,
                actor=record.actor,
                created_at=record.created_at,
            )
            session.add(row)
            await session.flush()
            return record.model_copy(update={"id": row.id})

    async def corrections(self, job_id: str) -> list[CorrectionRecord]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(SketchCorrectionRow)
                    .where(SketchCorrectionRow.job_id == job_id)
                    .order_by(SketchCorrectionRow.id)
                )
            ).all()
            return [
                CorrectionRecord(
                    id=r.id,
                    job_id=r.job_id,
                    revision=r.revision,
                    corrections=list(r.corrections),
                    actor=r.actor,
                    created_at=r.created_at,
                )
                for r in rows
            ]
