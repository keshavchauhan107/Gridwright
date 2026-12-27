"""Reader and writer for ``.nahb`` files.

A ``.nahb`` file is a sealed container (:mod:`gridwright.formats.nahb.crypto`, ADR 0013): an inner ZIP of
JSON documents encrypted with the server's key. Plain ZIP files are refused.

The inner ZIP is deterministic (stable entry order, sorted keys, fixed timestamps), so the same document
always produces the same plaintext apart from ``manifest.created_at``; the sealed bytes differ per write
because every file gets a fresh nonce. Readers defend against malformed or hostile archives: tampering
(GCM tag), path traversal, zip bombs, oversized entries and checksum mismatches.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from pydantic import ValidationError

from gridwright import __version__
from gridwright.core.errors import FileFormatError
from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.grid import GridModel
from gridwright.domain.hierarchy import Hierarchy
from gridwright.domain.network import FeederNetwork
from gridwright.formats.nahb.crypto import NahbKeyring, seal, unseal
from gridwright.formats.nahb.models import (
    DIAGRAMS_DIR,
    EQUIPMENT,
    FORMAT_VERSION,
    GRID,
    HIERARCHY,
    MANIFEST,
    MIMETYPE,
    NETWORKS_DIR,
    PROVENANCE,
    VALIDATION,
    EntryInfo,
    Manifest,
    NahbDocument,
)
from gridwright.sld.render import load_document

_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ReadLimits:
    max_entries: int = 20_000
    max_entry_bytes: int = 512 * 1024 * 1024
    max_total_bytes: int = 2 * 1024 * 1024 * 1024
    max_compression_ratio: float = 200.0


def _dumps(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def network_entry_name(feeder_code: str) -> str:
    return f"{NETWORKS_DIR}{_SAFE_NAME.sub('_', feeder_code)}.json"


def diagram_entry_name(feeder_code: str) -> str:
    return f"{DIAGRAMS_DIR}{_SAFE_NAME.sub('_', feeder_code)}.sld.json"


def referenced_equipment(
    networks: list[FeederNetwork], grid: GridModel | None = None
) -> set[tuple[EquipmentType, str]]:
    keys: set[tuple[EquipmentType, str]] = set()
    if grid is not None:
        keys |= {
            (EquipmentType.TRANSFORMER, t.equipment_id) for t in grid.power_transformers if t.equipment_id
        }
        keys |= {
            (EquipmentType.SHUNT_CAPACITOR, str(e.attributes["equipment_id"]))
            for e in grid.substation_equipment
            if e.kind == "capacitor_bank" and e.attributes.get("equipment_id")
        }
        for span in (*grid.hv_segments, *grid.lv_segments):
            if span.equipment_id:
                keys.add(
                    (
                        EquipmentType.CABLE if span.underground else EquipmentType.OVERHEAD_LINE,
                        span.equipment_id,
                    )
                )
    for net in networks:
        for device in net.devices:
            etype = EquipmentType.for_device(device.type)
            if etype and device.equipment_id:
                keys.add((etype, device.equipment_id))
        if net.source and net.source.equipment_id:
            keys.add((EquipmentType.SOURCE, net.source.equipment_id))
    return keys


def _entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_EPOCH)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def write_nahb(
    document: NahbDocument,
    target: Path | IO[bytes],
    *,
    created_at: dt.datetime | None = None,
    prune_equipment: bool = True,
    keyring: NahbKeyring | None = None,
) -> Manifest:
    """Write ``document`` sealed with the active key to ``target``. Returns the manifest that was written.

    ``keyring`` defaults to the keys in the application settings."""
    networks = sorted(document.networks, key=lambda n: n.feeder_code)
    equipment = document.equipment
    if prune_equipment:
        equipment = equipment.subset(referenced_equipment(networks, document.grid))
    equipment_items = sorted(equipment.items, key=lambda e: (e.type.value, e.id))

    payloads: dict[str, bytes] = {
        HIERARCHY: _dumps(document.hierarchy.model_dump(mode="json")),
        EQUIPMENT: _dumps({"items": [e.model_dump(mode="json") for e in equipment_items]}),
    }
    feeders: dict[str, str] = {}
    for net in networks:
        name = network_entry_name(net.feeder_code)
        if name in payloads:
            raise FileFormatError(f"Two feeders map to the same entry name {name!r}")
        payloads[name] = _dumps(net.model_dump(mode="json"))
        feeders[net.feeder_code] = name
    diagrams: dict[str, str] = {}
    for diagram in sorted(document.diagrams, key=lambda d: d.feeder_code):
        if diagram.feeder_code not in feeders:
            continue  # a diagram travels with its network only
        name = diagram_entry_name(diagram.feeder_code)
        payloads[name] = _dumps(diagram.dump())
        diagrams[diagram.feeder_code] = name
    if not document.grid.is_empty:
        payloads[GRID] = _dumps(document.grid.model_dump(mode="json"))
    if document.validation is not None:
        payloads[VALIDATION] = _dumps(document.validation)
    if document.provenance is not None:
        payloads[PROVENANCE] = _dumps(document.provenance)

    manifest = Manifest(
        app_version=__version__,
        created_at=created_at or dt.datetime.now(dt.UTC),
        title=document.title,
        author=document.author,
        mode=document.mode,
        feeders=feeders,
        diagrams=diagrams,
        entries={
            name: EntryInfo(sha256=_sha256(data), size=len(data)) for name, data in sorted(payloads.items())
        },
        stats={
            "feeders": len(networks),
            "nodes": sum(len(n.nodes) for n in networks),
            "sections": sum(len(n.sections) for n in networks),
            "devices": sum(len(n.devices) for n in networks),
            "diagrams": len(diagrams),
            "equipment": len(equipment_items),
        },
    )
    manifest_bytes = json.dumps(manifest.model_dump(mode="json"), sort_keys=True, indent=2).encode("utf-8")

    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        mimetype = zipfile.ZipInfo("mimetype", date_time=_ZIP_EPOCH)
        mimetype.compress_type = zipfile.ZIP_STORED
        zf.writestr(mimetype, MIMETYPE.encode("ascii"))
        zf.writestr(_entry(MANIFEST), manifest_bytes)
        for name in sorted(payloads):
            zf.writestr(_entry(name), payloads[name])
    sealed = seal(inner.getvalue(), keyring)
    if isinstance(target, Path):
        target.write_bytes(sealed)
    else:
        target.write(sealed)
    return manifest


def nahb_bytes(document: NahbDocument, **kwargs: Any) -> bytes:
    buffer = io.BytesIO()
    write_nahb(document, buffer, **kwargs)
    return buffer.getvalue()


def _source_bytes(source: Path | IO[bytes], limits: ReadLimits) -> bytes:
    if isinstance(source, Path):
        if source.stat().st_size > limits.max_total_bytes:
            raise FileFormatError("File is too large")
        return source.read_bytes()
    data = source.read(limits.max_total_bytes + 1)
    if len(data) > limits.max_total_bytes:
        raise FileFormatError("File is too large")
    return data


def open_inner(
    source: Path | IO[bytes], limits: ReadLimits = ReadLimits(), *, keyring: NahbKeyring | None = None
) -> io.BytesIO:
    """Decrypt a sealed .nahb file to its inner ZIP (refuses plain ZIPs and tampered files)."""
    return io.BytesIO(unseal(_source_bytes(source, limits), keyring))


def _check_archive(zf: zipfile.ZipFile, limits: ReadLimits) -> None:
    infos = zf.infolist()
    if not infos:
        raise FileFormatError("Empty archive")
    if len(infos) > limits.max_entries:
        raise FileFormatError(f"Too many entries ({len(infos)})")
    total = 0
    for info in infos:
        name = info.filename
        if name.startswith(("/", "\\")) or "\\" in name or ".." in name.split("/") or ":" in name:
            raise FileFormatError(f"Unsafe entry name {name!r}")
        if info.file_size > limits.max_entry_bytes:
            raise FileFormatError(f"Entry {name!r} is too large")
        if info.compress_size and info.file_size / info.compress_size > limits.max_compression_ratio:
            raise FileFormatError(f"Entry {name!r} has a suspicious compression ratio")
        total += info.file_size
    if total > limits.max_total_bytes:
        raise FileFormatError("Archive is too large when uncompressed")
    first = infos[0]
    if first.filename != "mimetype" or zf.read(first).decode("ascii", "replace").strip() != MIMETYPE:
        raise FileFormatError("Not a .nahb file: missing or wrong 'mimetype' entry")


def _major(version: str) -> int:
    try:
        return int(version.split(".", 1)[0])
    except ValueError as exc:
        raise FileFormatError(f"Invalid format version {version!r}") from exc


def read_manifest(
    source: Path | IO[bytes], limits: ReadLimits = ReadLimits(), *, keyring: NahbKeyring | None = None
) -> Manifest:
    inner = open_inner(source, limits, keyring=keyring)
    try:
        with zipfile.ZipFile(inner) as zf:
            _check_archive(zf, limits)
            return Manifest.model_validate_json(zf.read(MANIFEST))
    except (zipfile.BadZipFile, KeyError, ValidationError) as exc:
        raise FileFormatError(f"Invalid .nahb manifest: {exc}") from exc


def read_nahb(
    source: Path | IO[bytes],
    limits: ReadLimits = ReadLimits(),
    *,
    verify_checksums: bool = True,
    keyring: NahbKeyring | None = None,
) -> NahbDocument:
    """Decrypt, read and validate a sealed .nahb file."""
    return read_inner_zip(
        open_inner(source, limits, keyring=keyring), limits, verify_checksums=verify_checksums
    )


def read_inner_zip(
    source: Path | IO[bytes], limits: ReadLimits = ReadLimits(), *, verify_checksums: bool = True
) -> NahbDocument:
    """Read and validate an unencrypted inner ZIP (used after :func:`open_inner` and by ``gridwright nahb seal``
    to check a legacy plain file before sealing it). Never call this on untrusted uploads directly."""
    try:
        with zipfile.ZipFile(source) as zf:
            _check_archive(zf, limits)
            manifest = Manifest.model_validate_json(zf.read(MANIFEST))
            if _major(manifest.format_version) != _major(FORMAT_VERSION):
                raise FileFormatError(
                    f"Unsupported .nahb format version {manifest.format_version} (reader {FORMAT_VERSION})"
                )
            names = set(zf.namelist())

            def load(name: str) -> bytes:
                if name not in names:
                    raise FileFormatError(f"Missing entry {name!r}")
                data = zf.read(name)
                expected = manifest.entries.get(name)
                if verify_checksums and expected is not None and expected.sha256 != _sha256(data):
                    raise FileFormatError(f"Checksum mismatch for {name!r}")
                return data

            hierarchy = Hierarchy.model_validate_json(load(HIERARCHY))
            equipment = EquipmentLibrary.model_validate_json(load(EQUIPMENT))
            networks = [
                FeederNetwork.model_validate_json(load(path)) for _, path in sorted(manifest.feeders.items())
            ]
            diagrams = []
            for code, path in sorted(manifest.diagrams.items()):
                diagram = load_document(
                    json.loads(load(path))
                )  # 1.1 entries (gridplan.sld 1.0) are converted
                diagrams.append(diagram if diagram.feeder_code else diagram.stamp(feeder_code=code))
            grid = GridModel.model_validate_json(load(GRID)) if GRID in names else GridModel()
            validation = json.loads(load(VALIDATION)) if VALIDATION in names else None
            provenance = json.loads(load(PROVENANCE)) if PROVENANCE in names else None
    except zipfile.BadZipFile as exc:
        raise FileFormatError("Not a valid ZIP container") from exc
    except ValidationError as exc:
        raise FileFormatError(
            f"Invalid .nahb content: {exc.error_count()} validation error(s)",
            details={"errors": exc.errors(include_url=False)[:20]},
        ) from exc
    return NahbDocument(
        title=manifest.title,
        author=manifest.author,
        mode=manifest.mode,
        hierarchy=hierarchy,
        networks=networks,
        diagrams=diagrams,
        equipment=equipment,
        grid=grid,
        validation=validation,
        provenance=provenance,
    )
