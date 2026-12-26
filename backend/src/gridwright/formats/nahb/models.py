"""Data model of the ``.nahb`` file format (version 1).

A ``.nahb`` file is a sealed container (``crypto.py``: ``NAHB`` header + AES-256-GCM, ADR 0013) whose
plaintext is this ZIP:

``mimetype``                 ``application/vnd.nahb+zip`` (first entry, stored)
``manifest.json``            :class:`Manifest`
``hierarchy.json``           :class:`~gridwright.domain.hierarchy.Hierarchy`
``networks/<feeder>.json``   :class:`~gridwright.domain.network.FeederNetwork` (one per feeder; map positions
                             in ``EPSG:4326``)
``diagrams/<feeder>.sld.json`` :class:`~gridwright.sld.document.DiagramFile` (optional, one per feeder; the SLD
                             editor's document in ``SLD-GRID`` diagram units; since 1.2.0. Files of 1.1.0
                             hold a ``gridplan.sld`` 1.0 diagram there, converted on read)
``equipment.json``           :class:`~gridwright.domain.equipment.EquipmentLibrary` (referenced items only)
``grid.json``                :class:`~gridwright.domain.grid.GridModel` (optional; substations, HV lines, LV network and
                             structures; since 1.3.0, which also renamed the hierarchy levels)
``validation.json``          optional list of validation findings
``provenance.json``          optional free-form provenance (source, thread, command digest)
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from gridwright.domain.enums import NetworkMode
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel
from gridwright.domain.hierarchy import Hierarchy
from gridwright.domain.network import FeederNetwork
from gridwright.sld.document import COORDINATE_SYSTEM_ID, DIAGRAM_FORMAT, DiagramFile

FORMAT_NAME = "nahb"
FORMAT_VERSION = "1.3.0"
MIMETYPE = "application/vnd.nahb+zip"  # the inner ZIP's ``mimetype`` entry
MEDIA_TYPE = "application/vnd.nahb"  # HTTP media type of the sealed file
FILE_EXTENSION = ".nahb"

MANIFEST = "manifest.json"
HIERARCHY = "hierarchy.json"
EQUIPMENT = "equipment.json"
GRID = "grid.json"
VALIDATION = "validation.json"
PROVENANCE = "provenance.json"
NETWORKS_DIR = "networks/"
DIAGRAMS_DIR = "diagrams/"


class EntryInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)
    media_type: str = "application/json"


class Manifest(BaseModel):
    model_config = ConfigDict(extra="allow")  # forward compatible: newer minor versions may add fields

    format: Literal["nahb"] = "nahb"
    format_version: str = FORMAT_VERSION
    app_version: str
    created_at: dt.datetime
    title: str | None = None
    author: str | None = None
    mode: NetworkMode | None = None
    crs: str = Field(
        default="EPSG:4326", description="Coordinate system of the map positions in the networks"
    )
    diagram_crs: str = Field(
        default=COORDINATE_SYSTEM_ID, description="Coordinate system of the SLD diagrams"
    )
    diagram_format: str = Field(default=DIAGRAM_FORMAT, description="Format of the SLD entries")
    feeders: dict[str, str] = Field(default_factory=dict, description="feeder code -> entry path")
    diagrams: dict[str, str] = Field(default_factory=dict, description="feeder code -> SLD entry path")
    entries: dict[str, EntryInfo] = Field(default_factory=dict)
    stats: dict[str, int] = Field(default_factory=dict)


class NahbDocument(BaseModel):
    """In-memory representation of a .nahb file."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    author: str | None = None
    mode: NetworkMode | None = None
    hierarchy: Hierarchy = Field(default_factory=Hierarchy)
    networks: list[FeederNetwork] = Field(default_factory=list)
    diagrams: list[DiagramFile] = Field(default_factory=list)
    equipment: EquipmentLibrary = Field(default_factory=EquipmentLibrary)
    grid: GridModel = Field(default_factory=GridModel)
    validation: list[dict[str, Any]] | None = None
    provenance: dict[str, Any] | None = None

    def network(self, feeder_code: str) -> FeederNetwork | None:
        return next((n for n in self.networks if n.feeder_code == feeder_code), None)
