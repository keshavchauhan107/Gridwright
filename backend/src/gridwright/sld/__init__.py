"""Single-line diagrams: the editor's ``DiagramFile`` as the platform's SLD document (docs/sld-document.md).

* :mod:`gridwright.sld.document` - the document model, the symbol catalogue and its geometry;
* :mod:`gridwright.sld.render` - network -> diagram (automatic layout, reconciliation, legacy conversion);
* :mod:`gridwright.sld.sync` - diagram -> network (the commands a saved diagram stands for).
"""

from gridwright.sld.document import (
    COORDINATE_SYSTEM_ID,
    DIAGRAM_FORMAT,
    FORMAT_VERSION,
    GRID,
    DiagramFile,
    SldSource,
    Underlay,
    symbol_catalogue,
)
from gridwright.sld.layout import auto_layout
from gridwright.sld.render import load_document, relayout, render
from gridwright.sld.sync import DiagramMappingError, SyncPlan, annotate, plan

__all__ = [
    "COORDINATE_SYSTEM_ID",
    "DIAGRAM_FORMAT",
    "FORMAT_VERSION",
    "GRID",
    "DiagramFile",
    "DiagramMappingError",
    "SldSource",
    "SyncPlan",
    "Underlay",
    "annotate",
    "auto_layout",
    "load_document",
    "plan",
    "relayout",
    "render",
    "symbol_catalogue",
]
