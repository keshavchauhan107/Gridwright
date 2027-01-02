"""A stand-in for the Gridwright Study service: the routes the app uses, with results instead of solving."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx
import pytest

from gridwright.core.errors import NotFoundError
from gridwright.services.gridwright_study_client import GridStudyClient


class FakeStudy:
    def __init__(self) -> None:
        self.results: dict[str, dict[str, Any]] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self.has_revision = True

    @staticmethod
    def revision(body: dict[str, Any]) -> str:
        kept = [body.get("networks") or body.get("network"), body.get("equipment"), body.get("substation")]
        return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()

    def solve(self, body: dict[str, Any]) -> dict[str, Any]:
        sid = f"st_{len(self.results) + 1}"
        nets = body.get("networks") or [body["network"]]
        codes = [n["feeder_code"] for n in nets]
        self.requests[sid] = body
        self.results[sid] = {
            "study_id": sid, "feeder": body["substation"]["code"] if len(codes) > 1 else codes[0], "status": "done", "study_types": ["powerflow"],
            "input_revision": self.revision(body), "created": "2027-01-02T08:00:00.000+00:00",
            "summary": {"min_voltage_pu": 0.97}, "overlays": {"loading": "/l", "voltage": "/v"},
            "primary_overlay": "voltage", "overlay_levels": [1.0], "engine": {"converged": True, "version": "fake"},
            "violations": [{"rule_id": "STUDY-PF-001", "severity": "warning", "title": "Low voltage",
                            "message": f"found by {sid}", "feeder_code": codes[0], "element_ids": []}],
            **({"feeders": codes} if len(codes) > 1 else {}),
            **({"rerun_of": body["rerun_of"]} if "rerun_of" in body else {}),
        }  # fmt: skip
        return self.results[sid]

    async def call(self, _: GridStudyClient, method: str, path: str, **kw: Any) -> httpx.Response:
        body = json.loads(json.dumps(kw.get("json")))
        parts = path.strip("/").split("/")
        match [method, *parts]:
            case ["POST", "revision"] if self.has_revision:
                return httpx.Response(200, json={"input_revision": self.revision(body)})
            case ["POST", "studies" | "what-if"]:
                return httpx.Response(200, json=self.solve(body))
            case ["POST", "studies", sid, "rerun"] if sid in self.results:
                return httpx.Response(200, json=self.solve(self.requests[sid] | body | {"rerun_of": sid}))
            case ["GET", "studies"]:
                rows = [r for r in reversed(self.results.values()) if r["feeder"] == kw["params"]["feeder"]]
                return httpx.Response(200, json=rows)
            case ["GET", "studies", sid] if sid in self.results:
                return httpx.Response(200, json=self.results[sid])
            case ["GET", "studies", sid, "overlays", name] if sid in self.results:
                net = self.requests[sid].get("network") or self.requests[sid]["networks"][0]
                return httpx.Response(200, json={
                    "study_id": sid, "name": name, "feeder": self.results[sid]["feeder"], "level": 1.0,
                    "legend": {"kind": "sequential", "unit": "pu", "stops": [[0.9, "#e03131"], [1.0, "#2b8a3e"]]},
                    "values": [{"id": f"section:{x['id']}", "value": 0.97} for x in net["sections"]],
                })  # fmt: skip
        raise NotFoundError("Not found")

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeStudy:
        """Answer every call of the app's Study client."""

        async def call(client: GridStudyClient, method: str, path: str, **kw: Any) -> httpx.Response:
            return await self.call(client, method, path, **kw)

        monkeypatch.setattr(GridStudyClient, "_call", call)
        return self
