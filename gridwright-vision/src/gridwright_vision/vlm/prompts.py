"""Prompts and JSON schemas. Bump PROMPT_VERSION whenever wording changes (it is recorded in every report)."""

from __future__ import annotations

from gridwright_vision import catalogue

PROMPT_VERSION = "sldv-2026.10.1"

SYSTEM = (
    "You are a senior power-systems engineer who reads electrical single-line diagrams (SLDs): hand sketches, "
    "photos of printed boards and scanned drawings, in IEC, IEEE/ANSI and local Indian utility conventions. You "
    "report only what is drawn. When unsure, say 'unknown' rather than guessing."
)

_CLASSES = [*catalogue.CLASS_NAMES, "unknown"]

_SYMBOL_ITEM = {
    "type": "object",
    "properties": {
        "class": {"type": "string", "enum": _CLASSES},
        "name": {"type": ["string", "null"], "description": "designation written for it, e.g. VCB-2, DT-14"},
        "text": {"type": "string", "description": "all writing that belongs to it (ratings, names), verbatim"},
        "normally_open": {"type": "boolean"},
    },
    "required": ["class", "text", "normally_open"],
}

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": ["string", "null"]},
        "voltages_kv": {"type": "array", "items": {"type": "number"}},
        "marks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": ["symbol", "text", "other"]},
                    "symbols": {"type": "array", "items": _SYMBOL_ITEM},
                },
                "required": ["id", "kind", "symbols"],
            },
        },
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "is_busbar": {"type": "boolean"},
                    "label": {"type": ["string", "null"]},
                    "kv": {"type": ["number", "null"]},
                },
                "required": ["id", "is_busbar"],
            },
        },
        "connections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
                "required": ["a", "b"],
            },
        },
        "missed": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "class": {"type": "string", "enum": _CLASSES},
                    "near": {"type": "string", "description": "id of the nearest mark"},
                    "where": {"type": "string"},
                },
                "required": ["class", "near"],
            },
        },
    },
    "required": ["marks", "lines", "connections"],
}


def classify_text(symbol_ids: list[str], line_ids: list[str], *, tile: bool) -> str:
    where = (
        "This is one tile of a larger sheet; grey boxes belong to neighbouring tiles, ignore them except as context."
        if tile
        else "This is the whole sheet."
    )
    images = (
        "Image 1 has our numbered marks drawn on it; image 2 is the same picture without marks (use it to read "
        "writing hidden by the marks)."
    )
    return f"""Read this single-line diagram. {where}
{images}

We drew RED numbered boxes around every blob of ink that may be a symbol and BLUE boxes (ids B1, B2, ...) around
long straight lines. The boxes and numbers are ours, not part of the drawing.

1. For EVERY red mark in [{", ".join(symbol_ids) or "none"}] return an entry in "marks":
   - kind "symbol" if it contains electrical symbol(s), "text" if it is only writing, "other" for frames, title
     blocks, legends, arrows of notes, stains;
   - for a symbol mark, "symbols": the symbol(s) inside it. Usually one. If several symbols are drawn in a row
     inside one box (a bay drawn without gaps), list them in order top-to-bottom for a tall box, left-to-right
     for a wide box;
   - class from the catalogue below; "unknown" if it is a symbol you cannot identify;
   - name and text: the writing that belongs to that symbol (next to it, or joined by a leader line), verbatim;
   - normally_open: true only when it is marked NO / N/O / NOP / open, or drawn as an open tie point.
2. For every blue line in [{", ".join(line_ids) or "none"}] say if it is a busbar and give its label and kV.
3. "connections": pairs of marks (red or blue ids) joined DIRECTLY by a drawn wire, i.e. a path along wires that
   does not pass through another red mark. Through a busbar, connect each bay to the busbar's blue id, not to
   each other. Wires crossing WITHOUT a dot are NOT connected; a dot or a T-joint IS a connection.
4. "missed": electrical symbols you can see that have no red box around them.
5. "title" and "voltages_kv": the drawing title and every system voltage written on it.

Symbol catalogue:
{catalogue.prompt_table()}
"""


CRITIC_SCHEMA = {
    "type": "object",
    "properties": {
        "patches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["set_class", "set_open", "connect", "disconnect"]},
                    "mark": {"type": "string"},
                    "index": {"type": "integer", "description": "symbol index inside the mark, 0 when one symbol"},
                    "class": {"type": "string", "enum": _CLASSES},
                    "value": {"type": "boolean"},
                    "other": {"type": "string", "description": "the other mark for connect/disconnect"},
                    "reason": {"type": "string"},
                },
                "required": ["op", "mark", "reason"],
            },
        },
    },
    "required": ["patches"],
}


def critic_text() -> str:
    return f"""Image 1 is an original single-line diagram with our numbered marks. Image 2 is our reconstruction of it:
each box shows "[mark] class name", grey lines show which terminals we think are wired together (one star per
electrical node), and red circles are terminals we think are open (not connected).

Compare them carefully and list only real mistakes in the reconstruction, as patches:
- set_class (mark, index, class): a symbol was identified wrongly;
- set_open (mark, index, value): a switch is normally open (true) or closed (false), contrary to the reconstruction;
- connect (mark, other): two marks are joined by a wire in the original but not in the reconstruction;
- disconnect (mark, other): the reconstruction joins two marks that the original does not join.
Do not report layout or styling differences. If the reconstruction is right, return an empty list.

Symbol catalogue:
{catalogue.prompt_table()}
"""


DIRECT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": ["string", "null"]},
        "voltages_kv": {"type": "array", "items": {"type": "number"}},
        "components": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    **_SYMBOL_ITEM["properties"],
                    "box": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                            "description": "x0, y0, x1, y1 on a 0-1000 grid of the image width and height"},  # fmt: skip
                },
                "required": ["id", "class", "text", "normally_open", "box"],
            },
        },
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "label": {"type": ["string", "null"]},
                    "is_busbar": {"type": "boolean"},
                    "kv": {"type": ["number", "null"]},
                    "terminals": {"type": "array", "items": {"type": "string"},
                                  "description": "component terminals on this node as '<component id>.<0|1>'"},  # fmt: skip
                },
                "required": ["id", "terminals"],
            },
        },
    },
    "required": ["components", "nodes"],
}


def direct_text() -> str:
    return f"""Convert this single-line diagram into a netlist.

- "components": every electrical symbol, with class from the catalogue, its writing, normally_open, and its box on
  a 0-1000 grid (x0, y0, x1, y1). Busbars are NOT components; they are nodes.
- "nodes": every electrical node (a busbar, or a wire joining terminals). Two-terminal symbols have terminals 0
  (top/left, towards the supply) and 1; one-terminal symbols only 0. A terminal appears in exactly one node.
  Wires crossing WITHOUT a dot are separate nodes.

Symbol catalogue:
{catalogue.prompt_table()}
"""
