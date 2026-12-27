"""What stops a drawing call. Neither leaves anything half done (:meth:`gridwright.voice.drawing.draft.Draft.run`)."""

from __future__ import annotations

from collections.abc import Sequence


class DrawError(Exception):
    """Something that cannot be drawn or changed; ``message`` is said to the user."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class QuestionError(DrawError):
    """One thing the user has to say first. ``missing`` is the argument the answer fills; ``options`` are the refs of the
    elements the question offers, in order ("the second one")."""

    def __init__(self, question: str, missing: str, options: Sequence[str] = ()) -> None:
        super().__init__(question)
        self.missing = missing
        self.options = tuple(options)
