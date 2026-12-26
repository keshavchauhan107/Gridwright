from __future__ import annotations

import datetime as dt
import io
import json
import zipfile

import pytest

from gridwright.core.errors import FileFormatError
from gridwright.domain.enums import EquipmentType
from gridwright.formats.nahb import (
    MIMETYPE,
    NahbDocument,
    ReadLimits,
    json_schemas,
    nahb_bytes,
    read_manifest,
    read_nahb,
)
from gridwright.formats.nahb.crypto import NahbKeyError, NahbKeyring, generate_key_entry, seal, unseal
from gridwright.importers.cyme import CymeImportResult
from gridwright.sld import auto_layout

FIXED = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


def _doc(result: CymeImportResult) -> NahbDocument:
    return NahbDocument(
        title="test",
        hierarchy=result.hierarchy,
        networks=result.networks,
        equipment=result.library,
        provenance={"source": "unit-test"},
    )


def _zip(data: bytes) -> zipfile.ZipFile:
    """The inner ZIP of a sealed file."""
    return zipfile.ZipFile(io.BytesIO(unseal(data)))


def _rewrite(data: bytes, mutate: dict[str, bytes | None], first: str | None = None) -> bytes:
    """Copy a sealed file's inner archive, replacing (bytes) or removing (None) entries, and seal it again."""
    out = io.BytesIO()
    with _zip(data) as src, zipfile.ZipFile(out, "w") as dst:
        names = src.namelist()
        if first:
            dst.writestr(first, b"x")
        for name in names:
            if name in mutate:
                if mutate[name] is not None:
                    dst.writestr(name, mutate[name])  # type: ignore[arg-type]
            else:
                dst.writestr(name, src.read(name))
        for name, payload in mutate.items():
            if name not in names and payload is not None:
                dst.writestr(name, payload)
    return seal(out.getvalue())


class TestRoundTrip:
    def test_lossless(self, cyme_result: CymeImportResult) -> None:
        doc = _doc(cyme_result)
        back = read_nahb(io.BytesIO(nahb_bytes(doc, created_at=FIXED)))
        assert back.hierarchy == doc.hierarchy
        assert sorted(back.networks, key=lambda n: n.feeder_code) == sorted(
            doc.networks, key=lambda n: n.feeder_code
        )
        assert back.provenance == {"source": "unit-test"}
        assert back.title == "test"

    def test_equipment_is_pruned_to_references(self, cyme_result: CymeImportResult) -> None:
        back = read_nahb(io.BytesIO(nahb_bytes(_doc(cyme_result), created_at=FIXED)))
        keys = {e.key for e in back.equipment.items}
        assert (EquipmentType.CABLE, "11KV_3P_300_AL_XLPE") in keys
        assert (EquipmentType.SOURCE, "RIVERSIDE GRID_11KV") in keys
        assert (EquipmentType.TRANSFORMER, "3P_11/0.415KV_630KVA") not in keys  # never used

    def test_deterministic_plaintext_fresh_nonce(self, cyme_result: CymeImportResult) -> None:
        doc = _doc(cyme_result)
        a, b = nahb_bytes(doc, created_at=FIXED), nahb_bytes(doc, created_at=FIXED)
        assert a != b  # every file gets a fresh nonce
        assert unseal(a) == unseal(b)

    def test_layout_and_manifest(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result), created_at=FIXED)
        with _zip(data) as zf:
            first = zf.infolist()[0]
            assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
            assert zf.read("mimetype").decode() == MIMETYPE
            assert "networks/RVSD-11KV-000001.json" in zf.namelist()
        manifest = read_manifest(io.BytesIO(data))
        assert manifest.format_version == "1.3.0" and manifest.diagram_format == "gridplan.sld/2"
        assert manifest.stats["feeders"] == 2
        assert set(manifest.entries) >= {"hierarchy.json", "equipment.json", "provenance.json"}

    def test_diagrams_round_trip(self, cyme_result: CymeImportResult) -> None:
        doc = _doc(cyme_result)
        doc.diagrams = [auto_layout(n) for n in doc.networks]
        data = nahb_bytes(doc, created_at=FIXED)
        manifest = read_manifest(io.BytesIO(data))
        assert manifest.diagram_crs == "SLD-GRID" and manifest.crs == "EPSG:4326"
        assert manifest.diagrams["RVSD-11KV-000001"] == "diagrams/RVSD-11KV-000001.sld.json"
        assert manifest.stats["diagrams"] == len(doc.networks)
        back = read_nahb(io.BytesIO(data))
        assert sorted((d.feeder_code, d.dump()) for d in back.diagrams) == sorted(
            (d.feeder_code, d.dump()) for d in doc.diagrams
        )

    def test_reads_format_1_0_with_node_schematic_positions(self, cyme_result: CymeImportResult) -> None:
        """Files written before the SLD document kept a schematic point per node: they still load."""
        data = nahb_bytes(_doc(cyme_result), created_at=FIXED)
        with _zip(data) as zf:
            name = "networks/RVSD-11KV-000001.json"
            net = json.loads(zf.read(name))
            manifest = json.loads(zf.read("manifest.json"))
        for k, node in enumerate(net["nodes"]):
            node["schematic_xy"] = [k * 40.0, 0.0]
        manifest["format_version"] = "1.0.0"
        manifest["entries"].pop(name)  # no checksum for the rewritten entry
        manifest.pop("diagrams")
        old = _rewrite(data, {name: json.dumps(net).encode(), "manifest.json": json.dumps(manifest).encode()})
        back = read_nahb(io.BytesIO(old))
        loaded = next(n for n in back.networks if n.feeder_code == "RVSD-11KV-000001")
        assert len(loaded.nodes) == len(net["nodes"]) and back.diagrams == []

    def test_empty_document(self) -> None:
        back = read_nahb(io.BytesIO(nahb_bytes(NahbDocument())))
        assert back.networks == [] and back.validation is None


class TestHostileFiles:
    def test_not_a_nahb_file(self) -> None:
        with pytest.raises(FileFormatError, match=r"Not a .nahb file"):
            read_nahb(io.BytesIO(b"hello"))

    def test_sealed_garbage_is_not_a_zip(self) -> None:
        with pytest.raises(FileFormatError, match="ZIP"):
            read_nahb(io.BytesIO(seal(b"hello")))

    def test_wrong_mimetype(self, cyme_result: CymeImportResult) -> None:
        data = _rewrite(nahb_bytes(_doc(cyme_result)), {"mimetype": b"application/zip"})
        with pytest.raises(FileFormatError, match="mimetype"):
            read_nahb(io.BytesIO(data))

    def test_checksum_mismatch(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        with _zip(data) as zf:
            hierarchy = json.loads(zf.read("hierarchy.json"))
        hierarchy["regions"][0]["name"] = "tampered"
        tampered = _rewrite(data, {"hierarchy.json": json.dumps(hierarchy).encode()})
        with pytest.raises(FileFormatError, match="Checksum"):
            read_nahb(io.BytesIO(tampered))
        assert read_nahb(io.BytesIO(tampered), verify_checksums=False).hierarchy.regions[0].name == "tampered"

    def test_path_traversal(self, cyme_result: CymeImportResult) -> None:
        data = _rewrite(nahb_bytes(_doc(cyme_result)), {"../evil.json": b"{}"})
        with pytest.raises(FileFormatError, match="Unsafe"):
            read_nahb(io.BytesIO(data))

    def test_major_version(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        with _zip(data) as zf:
            manifest = json.loads(zf.read("manifest.json"))
        manifest["format_version"] = "2.0.0"
        with pytest.raises(FileFormatError, match="Unsupported"):
            read_nahb(io.BytesIO(_rewrite(data, {"manifest.json": json.dumps(manifest).encode()})))

    def test_zip_bomb_ratio(self) -> None:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(zipfile.ZipInfo("mimetype"), MIMETYPE)
            zf.writestr("manifest.json", b"0" * 5_000_000)
        with pytest.raises(FileFormatError, match="compression ratio"):
            read_nahb(io.BytesIO(seal(out.getvalue())))

    def test_limits(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        with pytest.raises(FileFormatError, match="Too many entries"):
            read_nahb(io.BytesIO(data), ReadLimits(max_entries=2))

    def test_invalid_content(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        bad = _rewrite(data, {"hierarchy.json": b'{"regions": [{"code": ""}]}'})
        with pytest.raises(FileFormatError, match="validation error"):
            read_nahb(io.BytesIO(bad), verify_checksums=False)


class TestSealing:
    """ADR 0013: a .nahb file opens only with the server's key."""

    def test_file_is_not_a_zip(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        assert data[:4] == b"NAHB" and data[4] == 2
        assert not zipfile.is_zipfile(io.BytesIO(data))  # renaming to .zip does not help
        assert b"RVSD" not in data and b"hierarchy.json" not in data  # nothing readable leaks

    def test_plain_zip_is_refused(self, cyme_result: CymeImportResult) -> None:
        plain = unseal(nahb_bytes(_doc(cyme_result)))
        with pytest.raises(FileFormatError, match="Unencrypted"):
            read_nahb(io.BytesIO(plain))
        with pytest.raises(FileFormatError, match="Unencrypted"):
            read_manifest(io.BytesIO(plain))

    def test_any_modified_byte_is_refused(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        for offset in (8, len(data) // 2, len(data) - 1):  # key id, ciphertext, tag
            bad = bytearray(data)
            bad[offset] ^= 0x01
            with pytest.raises(FileFormatError):
                read_nahb(io.BytesIO(bytes(bad)))

    def test_wrong_server_key_cannot_open(self, cyme_result: CymeImportResult) -> None:
        data = nahb_bytes(_doc(cyme_result))
        other = NahbKeyring.parse([generate_key_entry("test")])  # same id, different key
        with pytest.raises(FileFormatError, match="damaged or was modified"):
            read_nahb(io.BytesIO(data), keyring=other)
        stranger = NahbKeyring.parse([generate_key_entry("other")])
        with pytest.raises(NahbKeyError, match="does not have"):
            read_nahb(io.BytesIO(data), keyring=stranger)

    def test_key_rotation_keeps_old_files_readable(self, cyme_result: CymeImportResult) -> None:
        old_entry = generate_key_entry("k1")
        old = NahbKeyring.parse([old_entry])
        rotated = NahbKeyring.parse([generate_key_entry("k2"), old_entry])
        data = nahb_bytes(_doc(cyme_result), keyring=old)
        assert read_nahb(io.BytesIO(data), keyring=rotated).title == "test"
        assert nahb_bytes(_doc(cyme_result), keyring=rotated)[7:9] == b"k2"

    def test_no_key_configured(self, cyme_result: CymeImportResult) -> None:
        with pytest.raises(NahbKeyError, match=r"No .nahb encryption key"):
            nahb_bytes(_doc(cyme_result), keyring=NahbKeyring(()))

    @pytest.mark.parametrize("entry", ["nokey", "bad id!:AAAA", "k:not*base64", "k:" + "A" * 10])
    def test_malformed_keys(self, entry: str) -> None:
        with pytest.raises(NahbKeyError):
            NahbKeyring.parse([entry])


def test_json_schemas() -> None:
    schemas = json_schemas()
    assert set(schemas) == {
        "manifest.schema.json",
        "hierarchy.schema.json",
        "network.schema.json",
        "equipment.schema.json",
        "sld.schema.json",
        "grid.schema.json",
    }
    network = schemas["network.schema.json"]
    assert network["$schema"].endswith("2020-12/schema")
    assert "sections" in network["properties"]
