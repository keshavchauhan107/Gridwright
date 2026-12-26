"""The ``.nahb`` file format: a versioned ZIP of JSON documents, sealed with the server's key (ADR 0013)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel
from gridwright.domain.hierarchy import Hierarchy
from gridwright.domain.network import FeederNetwork
from gridwright.formats.nahb.codec import ReadLimits, nahb_bytes, read_manifest, read_nahb, write_nahb
from gridwright.formats.nahb.crypto import NahbKeyError, NahbKeyring
from gridwright.formats.nahb.models import (
    FILE_EXTENSION,
    FORMAT_VERSION,
    MEDIA_TYPE,
    MIMETYPE,
    Manifest,
    NahbDocument,
)
from gridwright.sld.document import DiagramFile

__all__ = [
    "FILE_EXTENSION",
    "FORMAT_VERSION",
    "MEDIA_TYPE",
    "MIMETYPE",
    "Manifest",
    "NahbDocument",
    "NahbKeyError",
    "NahbKeyring",
    "ReadLimits",
    "json_schemas",
    "nahb_bytes",
    "read_manifest",
    "read_nahb",
    "write_nahb",
]


def json_schemas() -> dict[str, dict[str, Any]]:
    """JSON Schemas for every entry of a .nahb file, keyed by file name."""
    models: dict[str, type[BaseModel]] = {
        "manifest.schema.json": Manifest,
        "hierarchy.schema.json": Hierarchy,
        "network.schema.json": FeederNetwork,
        "equipment.schema.json": EquipmentLibrary,
        "grid.schema.json": GridModel,
        "sld.schema.json": DiagramFile,
    }
    schemas: dict[str, dict[str, Any]] = {}
    for name, model in models.items():
        schema = model.model_json_schema(mode="serialization", by_alias=True)
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"https://gridplan.local/schemas/{FORMAT_VERSION}/{name}"
        schemas[name] = schema
    return schemas
