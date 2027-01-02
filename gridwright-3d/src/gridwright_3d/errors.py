"""Errors the API reports with a code and a message for people."""

from __future__ import annotations

from typing import Any


class SceneError(Exception):
    code = "scene_error"
    status = 500

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message} | ({"details": self.details} if self.details else {})


class InvalidRequest(SceneError):
    code, status = "invalid_request", 422


class NothingToShow(SceneError):
    code, status = "nothing_to_show", 422


class NotFound(SceneError):
    code, status = "not_found", 404


class NotReady(SceneError):
    code, status = "not_ready", 409


class TooLarge(SceneError):
    code, status = "too_large", 413


class NoRoom(SceneError):
    code, status = "no_room", 507
