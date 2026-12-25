# ADR 0002: `.nahb` is a ZIP container of JSON

Status: accepted (2026-10-11); amended by [ADR 0013](0013-sealed-nahb-files.md) (2026-11-15): the ZIP is now the
plaintext of a sealed, AES-256-GCM encrypted container, and plain ZIP files are refused.

## Context
Users need a native file to exchange networks. It must be compact, inspectable, versioned, safe to open,
and diff-friendly.

## Decision
A ZIP container with a stored `mimetype` entry, a `manifest.json` (version, checksums, feeder index),
and one JSON document per concern and per feeder. JSON Schemas are generated from the Pydantic models.

## Alternatives considered
- Single JSON file: simple, but large files are slow to parse partially and do not compress.
- SQLite/GeoPackage: strong for GIS, but opaque to diff and heavier to validate.

## Consequences
- The full sample network compresses to 2.2 MB.
- Readers must enforce zip-safety limits (implemented in `formats/nahb/codec.py`).
