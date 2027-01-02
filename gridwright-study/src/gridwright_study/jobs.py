"""Job queue: studies run in worker processes (one OpenDSS engine each) and land in the result store."""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import traceback
from pathlib import Path
from typing import Any

import structlog

from gridwright_study.errors import InvalidRequest, StudyError
from gridwright_study.model import StudyRequest
from gridwright_study.platform import scenario_equipment
from gridwright_study.results import ResultStore, new_study_id

log = structlog.get_logger("gridwright_study.jobs")

# what a rerun may replace: the network and what comes with it
_INPUTS = {"network", "networks", "substation", "equipment", "profiles"}


def execute(study_id: str, request: dict[str, Any], results_dir: str) -> str:
    """Worker entry point (runs in a child process): solve, store, return the final status."""
    from gridwright_study.studies import run

    store = ResultStore(Path(results_dir))
    store.set_status(study_id, "running", "solving")
    try:
        req = StudyRequest.model_validate(request)
        outcome = run(req, study_id, store.reference(req.compare_with))
        store.save(study_id, outcome.result, outcome.overlays, outcome.artifacts, outcome.tables)
        return "done"
    except StudyError as exc:
        store.set_status(study_id, "failed", error=exc.to_dict())
        return "failed"
    except Exception as exc:  # anything else: keep the trace for the logs, a short message for the user
        store.set_status(
            study_id,
            "failed",
            error={
                "error": "internal",
                "message": f"{type(exc).__name__}: {exc}",
                "details": traceback.format_exc()[-2000:],
            },
        )
        return "failed"


class Jobs:
    def __init__(self, store: ResultStore, workers: int, inline: bool = False) -> None:
        self.store = store
        self.inline = inline
        self.pool: cf.Executor = cf.ThreadPoolExecutor(1) if inline else cf.ProcessPoolExecutor(max_workers=workers)
        self.futures: dict[str, cf.Future[str]] = {}

    def submit(self, raw: dict[str, Any]) -> tuple[str, bool]:
        """Validate and queue. Returns (study_id, reused) — a repeated request_id returns the earlier study."""
        try:
            req = StudyRequest.model_validate(raw)
        except Exception as exc:
            errors = getattr(exc, "errors", lambda: [])()
            raise InvalidRequest(
                "The study request is not valid",
                [{"loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in errors][:10] or str(exc),
            ) from exc
        if req.request_id:
            existing = self.store.find_request(req.request_id)
            if existing:
                return existing, True
        self.store.reference(req.compare_with)  # an unknown study is refused now, not after the solve
        study_id = new_study_id()
        data = req.model_dump(mode="json", exclude_none=True)
        self.store.create(study_id, data, req.feeder_code, req.kinds())
        self.futures[study_id] = self.pool.submit(execute, study_id, data, str(self.store.root))
        log.info("study queued", study_id=study_id, feeder=req.feeder_code, types=req.kinds())
        return study_id, False

    def rerun(self, study_id: str, inputs: dict[str, Any] | None = None) -> str:
        """Run an earlier study again as a new one: the same question, on the network given in ``inputs`` or, without
        one, on the network it had. The earlier study stays as it is. Returns the new study id."""
        inputs = inputs or {}
        if unknown := sorted(set(inputs) - _INPUTS):
            raise InvalidRequest(
                f"A rerun takes {', '.join(sorted(_INPUTS))}; it cannot change {', '.join(unknown)}. "
                "Start a new study for that."
            )
        request = self.store.request(study_id)
        request.pop("request_id", None)  # it would return the earlier study
        if "network" in inputs or "networks" in inputs:
            for key in ("network", "networks", "substation"):
                request.pop(key, None)
        if "equipment" in inputs:  # the network's own; what the scenario borrowed from the library comes along
            given = {(e.get("type"), e.get("id")) for e in inputs["equipment"]}
            borrowed = scenario_equipment(request.get("scenario")) - given
            earlier = [e for e in request.get("equipment") or [] if (e.get("type"), e.get("id")) in borrowed]
            inputs = inputs | {"equipment": [*inputs["equipment"], *earlier]}
        new_id, _ = self.submit(request | inputs | {"rerun_of": study_id})
        return new_id

    async def wait(self, study_id: str, seconds: float) -> None:
        fut = self.futures.get(study_id)
        if fut is None or seconds <= 0:
            return
        try:
            await asyncio.wait_for(asyncio.wrap_future(fut), timeout=seconds)
        except TimeoutError:
            return

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
