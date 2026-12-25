"""Read objects out of a JSON reply while it is still being streamed.

``ArrayItems("symbols")`` follows the array ``"symbols": [ {...}, {...}, ...`` in a growing text and hands back
each object as soon as its closing brace arrives, so a long answer can be shown item by item. It also salvages
the complete items of a reply that was cut off (output token limit).
"""

from __future__ import annotations

import json
import re
from typing import Any


class ArrayItems:
    def __init__(self, key: str) -> None:
        self._start = re.compile(r'"' + re.escape(key) + r'"\s*:\s*\[')
        self.reset()

    def reset(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.done = False
        self._seen = 0
        self._cursor: int | None = None  # next character to scan (inside the array)
        self._depth = 0  # nesting inside the current item
        self._in_string = False
        self._escape = False
        self._item_start = -1

    def feed(self, text: str) -> list[dict[str, Any]]:
        """Scan the text so far; return the items completed since the previous call."""
        if len(text) < self._seen:  # the reply started again (a retry)
            self.reset()
        self._seen = len(text)
        if self.done:
            return []
        if self._cursor is None:
            match = self._start.search(text)
            if match is None:
                return []
            self._cursor = match.end()
        new: list[dict[str, Any]] = []
        i = self._cursor
        while i < len(text):
            ch = text[i]
            if self._in_string:
                if self._escape:
                    self._escape = False
                elif ch == "\\":
                    self._escape = True
                elif ch == '"':
                    self._in_string = False
            elif ch == '"':
                self._in_string = True
            elif ch in "{[":
                if self._depth == 0:
                    self._item_start = i
                self._depth += 1
            elif ch in "}]":
                if self._depth == 0:  # the array's own closing bracket
                    self.done = True
                    i += 1
                    break
                self._depth -= 1
                if self._depth == 0:
                    try:
                        value = json.loads(text[self._item_start : i + 1])
                    except json.JSONDecodeError:
                        value = None
                    if isinstance(value, dict):
                        self.items.append(value)
                        new.append(value)
            i += 1
        self._cursor = i
        return new


def salvage(text: str, keys: tuple[str, ...]) -> dict[str, Any]:
    """The complete items of each array in a (possibly truncated) JSON reply."""
    out: dict[str, Any] = {}
    for key in keys:
        reader = ArrayItems(key)
        reader.feed(text)
        out[key] = reader.items
    return out
