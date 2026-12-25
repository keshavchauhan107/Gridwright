"""Errors with a stable code the API maps to HTTP statuses and the agent can explain."""

from __future__ import annotations

from typing import Any


class StudyError(Exception):
    code = "study_error"
    status = 400

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.details is not None:
            out["details"] = self.details
        return out


class InvalidRequest(StudyError):
    code = "invalid_request"
    status = 422


class UnknownId(StudyError):
    code = "unknown_id"
    status = 422


class PlaceUnresolved(StudyError):
    code = "place_unresolved"
    status = 422


class NotSupported(StudyError):
    code = "not_supported"
    status = 422


class EngineError(StudyError):
    code = "engine_error"
    status = 500


class NotFound(StudyError):
    code = "not_found"
    status = 404
