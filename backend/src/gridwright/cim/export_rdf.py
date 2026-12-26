"""CIM RDF/XML export of a feeder (CIMXML conventions, IEC 61970-552 style; docs/sld-sketch-import.md, step 4).

The CIM view built by :func:`gridwright.cim.mapping.feeder_to_cim` is written as RDF/XML:

* every object is ``<cim:Class rdf:ID="_<mRID>">``; references are ``rdf:resource="#_<mRID>"``;
* properties are qualified by the class that declares them (``cim:Conductor.length``,
  ``cim:Terminal.ConductingEquipment``), looked up in the ontology (``gridwright.cim.ontology``);
* values use SI units as the CDPSM profile does (V, VA, W, m, A): the platform's kV and kVA are converted;
* embedded position lists become ``PositionPoint`` / ``DiagramObjectPoint`` objects;
* properties the ontology does not declare are written in the ``gp:`` extension namespace, never dropped.

:func:`check_export` verifies the document: unique identifiers, resolvable references and the mandatory
associations of the ontology (multiplicity ``1`` / ``1..*``).
"""

from __future__ import annotations

import datetime as dt
import uuid
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any

from pydantic import BaseModel, Field

from gridwright.cim.mapping import CimModel, CimObject, mrid
from gridwright.cim.ontology import ancestors, cim_classes

CIM_NS = "http://iec.ch/TC57/CIM100#"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
MD_NS = "http://iec.ch/TC57/61970-552/ModelDescription/1#"
GP_NS = "https://gridplan.local/cim-extension#"
_KV_ATTRS = {"nominalVoltage", "ratedU", "ratedVoltage", "nomU"}
_KVA_ATTRS = {"ratedS", "ratedPower"}
_KW_ATTRS = {"p"}
_ENUMS = {("Terminal", "phases"): "PhaseCode", ("UsagePoint", "phaseCode"): "PhaseCode"} | {
    (cls, "materialKind"): "StructureMaterialKind"
    for cls in ("Structure", "Pole", "Tower", "UndergroundStructure")
}
_FALLBACK_OWNERS = {"name": "IdentifiedObject", "mRID": "IdentifiedObject", "description": "IdentifiedObject"}
# Standard CIM properties whose owning end the compact ontology does not list.
_ASSOCIATION_OWNERS = {
    ("PositionPoint", "Location"): "PositionPoint",
    ("DiagramObjectPoint", "DiagramObject"): "DiagramObjectPoint",
}

ET.register_namespace("cim", CIM_NS)
ET.register_namespace("rdf", RDF_NS)
ET.register_namespace("md", MD_NS)
ET.register_namespace("gp", GP_NS)


class ExportReport(BaseModel):
    feeder_code: str
    objects: int
    counts: dict[str, int] = Field(default_factory=dict)
    extension_properties: list[str] = Field(default_factory=list, description="Written in the gp: namespace")
    problems: list[str] = Field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.problems


def _owner(cls: str, prop: str, kind: str) -> str | None:
    if kind == "association" and (cls, prop) in _ASSOCIATION_OWNERS:
        return _ASSOCIATION_OWNERS[(cls, prop)]
    classes = cim_classes()
    for name in ancestors(cls):
        c = classes[name]
        if kind == "attribute" and prop in c.attributes:
            return name
        if kind == "association" and any(a.role == prop for a in c.associations):
            return name
    if kind == "attribute" and prop in _FALLBACK_OWNERS and cls in classes:
        return _FALLBACK_OWNERS[prop]
    return None


def _value(name: str, value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        number = float(value)
        if name in _KV_ATTRS or name in _KVA_ATTRS or name in _KW_ATTRS:
            number *= 1000
        return f"{number:.10g}" if not number.is_integer() else str(int(number))
    return str(value)


def _rid(mrid: str) -> str:
    return f"_{mrid}"


def _point_objects(obj: CimObject) -> list[CimObject]:
    """Embedded coordinate lists as CIM point objects."""
    out = []
    if obj.cls == "Location":
        for i, (x, y, *z) in enumerate(obj.attributes.get("positionPoints") or [], start=1):
            out.append(
                CimObject(
                    mrid=str(uuid.uuid5(uuid.UUID(int=0), f"{obj.mrid}/pp{i}")),
                    cls="PositionPoint",
                    attributes={
                        "xPosition": x,
                        "yPosition": y,
                        "zPosition": z[0] if z else None,
                        "sequenceNumber": i,
                    },
                    refs={"Location": obj.mrid},
                )
            )
    if obj.cls == "DiagramObject":
        for i, (x, y) in enumerate(obj.attributes.get("points") or [], start=1):
            out.append(
                CimObject(
                    mrid=str(uuid.uuid5(uuid.UUID(int=0), f"{obj.mrid}/dp{i}")),
                    cls="DiagramObjectPoint",
                    attributes={"xPosition": x, "yPosition": y, "sequenceNumber": i},
                    refs={"DiagramObject": obj.mrid},
                )
            )
    return out


def feeder_to_rdf(
    model: CimModel, *, description: str | None = None, substation: tuple[str, str] | None = None
) -> tuple[str, ExportReport]:
    """The CIM model as an RDF/XML document, with an export report.

    ``substation`` (code, name) adds the feeder's energising Substation so the document is self-contained.
    """
    root = ET.Element(f"{{{RDF_NS}}}RDF")
    header = ET.SubElement(root, f"{{{MD_NS}}}FullModel", {f"{{{RDF_NS}}}about": f"urn:uuid:{uuid.uuid4()}"})
    ET.SubElement(header, f"{{{MD_NS}}}Model.created").text = dt.datetime.now(dt.UTC).isoformat(
        timespec="seconds"
    )
    ET.SubElement(header, f"{{{MD_NS}}}Model.description").text = (
        description or f"Feeder {model.feeder_code} exported by Gridwright"
    )
    ET.SubElement(header, f"{{{MD_NS}}}Model.modelingAuthoritySet").text = "https://gridplan.local"

    objects = list(model.objects)
    for obj in model.objects:
        objects += _point_objects(obj)
    if substation is not None:
        known = {o.mrid for o in objects}
        station_mrid = mrid("substation", substation[0])
        if station_mrid not in known and any(
            o.refs.get("NormalEnergizingSubstation") == station_mrid for o in objects
        ):
            objects.append(
                CimObject(
                    mrid=station_mrid,
                    cls="Substation",
                    name=substation[1],
                    source=f"substation:{substation[0]}",
                )
            )
    extensions: set[str] = set()
    embedded = {"positionPoints", "points"}
    for obj in objects:
        el = ET.SubElement(root, f"{{{CIM_NS}}}{obj.cls}", {f"{{{RDF_NS}}}ID": _rid(obj.mrid)})
        if obj.name:
            ET.SubElement(el, f"{{{CIM_NS}}}IdentifiedObject.name").text = obj.name
        ET.SubElement(el, f"{{{CIM_NS}}}IdentifiedObject.mRID").text = obj.mrid
        for name, value in sorted(obj.attributes.items()):
            if value is None or name in embedded:
                continue
            owner = _owner(obj.cls, name, "attribute")
            if (obj.cls, name) in _ENUMS:
                enum = _ENUMS[(obj.cls, name)]
                ET.SubElement(
                    el,
                    f"{{{CIM_NS}}}{owner or obj.cls}.{name}",
                    {f"{{{RDF_NS}}}resource": f"{CIM_NS}{enum}.{value}"},
                )
            elif owner is not None:
                ET.SubElement(el, f"{{{CIM_NS}}}{owner}.{name}").text = _value(name, value)
            else:
                extensions.add(f"{obj.cls}.{name}")
                ET.SubElement(el, f"{{{GP_NS}}}{obj.cls}.{name}").text = _value(name, value)
        for role, target in sorted(obj.refs.items()):
            owner = _owner(obj.cls, role, "association")
            tag = f"{{{CIM_NS}}}{owner}.{role}" if owner else f"{{{GP_NS}}}{obj.cls}.{role}"
            if owner is None:
                extensions.add(f"{obj.cls}.{role}")
            for t in [target] if isinstance(target, str) else target:
                ET.SubElement(el, tag, {f"{{{RDF_NS}}}resource": f"#{_rid(t)}"})
    ET.indent(root)
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
    report = check_export(xml, model.feeder_code)
    report.extension_properties = sorted(extensions)
    return xml, report


def check_export(xml: str, feeder_code: str = "") -> ExportReport:
    """Structural checks of a CIM RDF/XML document against the ontology."""
    problems: list[str] = []
    root = ET.fromstring(xml)  # noqa: S314 - the document was produced by feeder_to_rdf
    ids: Counter[str] = Counter()
    classes: dict[str, str] = {}
    refs: list[tuple[str, str, str]] = []  # (from id, property, target)
    props: dict[str, set[str]] = {}
    for el in root:
        if not el.tag.startswith(f"{{{CIM_NS}}}"):
            continue
        rid = el.get(f"{{{RDF_NS}}}ID") or ""
        ids[rid] += 1
        cls = el.tag.split("}", 1)[1]
        classes[rid] = cls
        props[rid] = set()
        for child in el:
            prop = child.tag.split("}", 1)[1].split(".", 1)[-1]
            props[rid].add(prop)
            target = child.get(f"{{{RDF_NS}}}resource")
            if target and target.startswith("#"):
                refs.append((rid, prop, target[1:]))
    problems += [f"duplicate rdf:ID {i}" for i, n in ids.items() if n > 1]
    problems += [f"{classes[s]} {s}: {p} refers to missing {t}" for s, p, t in refs if t not in classes]
    ontology = cim_classes()
    for rid, cls in classes.items():
        for name in ancestors(cls):
            for assoc in ontology[name].associations:
                if assoc.multiplicity in ("1", "1..*") and assoc.role not in props[rid]:
                    # Navigable from the other end only (e.g. ConnectivityNode.Terminals): not required here.
                    if assoc.role.endswith("s") and assoc.multiplicity == "1..*":
                        continue
                    problems.append(f"{cls} {rid}: missing mandatory {name}.{assoc.role}")
    counts = Counter(classes.values())
    return ExportReport(
        feeder_code=feeder_code, objects=len(classes), counts=dict(sorted(counts.items())), problems=problems
    )
