"""Domain and application error hierarchy. API handlers map these to RFC 9457 problem details."""

from __future__ import annotations

from typing import Any


class GridPlanError(Exception):
    """Base class for all expected errors."""

    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(GridPlanError):
    status_code = 404
    code = "not_found"


class ConflictError(GridPlanError):
    status_code = 409
    code = "conflict"


class ValidationFailedError(GridPlanError):
    status_code = 422
    code = "validation_failed"


class FileFormatError(GridPlanError):
    status_code = 400
    code = "invalid_file"


class SourceDataError(GridPlanError):
    status_code = 422
    code = "source_data_error"


class DependencyUnavailableError(GridPlanError):
    status_code = 503
    code = "dependency_unavailable"
