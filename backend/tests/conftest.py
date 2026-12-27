from __future__ import annotations

import os
from pathlib import Path

# .nahb files are sealed with the configured key (ADR 0013): tests use a fixed key, never the real key file.
TEST_NAHB_KEY = "test:" + "A" * 43  # an all-zero 32-byte key, base64url
os.environ["GRIDWRIGHT_NAHB_KEYS"] = TEST_NAHB_KEY
os.environ["GRIDWRIGHT_NAHB_KEYS_FILE"] = ""

import pytest  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from gridwright.config import Settings  # noqa: E402
from gridwright.design.builder import BuildResult, build_feeder  # noqa: E402
from gridwright.design.spec import FeederDesignSpec  # noqa: E402
from gridwright.domain.equipment import EquipmentLibrary  # noqa: E402
from gridwright.domain.hierarchy import Substation  # noqa: E402
from gridwright.formats.nahb import NahbDocument  # noqa: E402
from gridwright.importers.cyme import CymeImportResult, InMemorySource, import_cyme_sources  # noqa: E402
from gridwright.services.container import Services, build_services  # noqa: E402
from gridwright.store.memory import MemoryStore  # noqa: E402
from tests.fixtures.cim_export import write_cim_export  # noqa: E402
from tests.fixtures.cyme_tables import EQUIPMENT_TABLES, NETWORK_TABLES  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
TRAINING_DATA_DIR = REPO_ROOT / "training data"

STATION = Substation(
    code="RVSD",
    name="RIVERSIDE GRID",
    sub_region_code="HILLTOP",
    location=(77.2555, 28.7123),
    source_equipment_ids=("RIVERSIDE GRID_11KV",),
)


@pytest.fixture
def cyme_result() -> CymeImportResult:
    return import_cyme_sources(InMemorySource(EQUIPMENT_TABLES), InMemorySource(NETWORK_TABLES))


@pytest.fixture
def library(cyme_result: CymeImportResult) -> EquipmentLibrary:
    return cyme_result.library


def build(library: EquipmentLibrary, **spec: object) -> BuildResult:
    values = {"substation_code": "RVSD", "name": "Test Feeder", "dt_count": 6, "rmu_count": 2, **spec}
    return build_feeder(FeederDesignSpec.model_validate(values), library, STATION)


@pytest.fixture
def built(library: EquipmentLibrary) -> BuildResult:
    return build(library)


#: backend/.env may choose other models (free models only, reasoning off, a voice model...): tests expect the
#: code defaults for these, whatever the developer's .env says.
_LLM_MODEL_DEFAULTS = {
    name: Settings.model_fields[name].get_default(call_default_factory=True)
    for name in (
        "llm_model_planner",
        "llm_model_fast",
        "llm_model_vision",
        "llm_model_voice",
        "llm_model_voice_text",
        "llm_models_voice_look",
        "llm_fallback_models",
        "llm_free_only",
        "llm_reasoning_planner",
        "llm_reasoning_fast",
        "llm_reasoning_vision",
        "llm_reasoning_voice",
        "llm_reasoning_voice_text",
        "llm_reasoning_voice_look",
        "llm_free_rpm",
        "llm_free_rpd",
        "llm_free_wait_seconds",
        "llm_capabilities_ttl_hours",
    )
}


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        **_LLM_MODEL_DEFAULTS,
        database_url=None,
        environment="test",
        workspace_file=tmp_path / "ws.nahb",
        knowledge_dir=tmp_path / "knowledge",
        auto_import_cyme=False,
        auto_import_cim=False,
        geo_offline=True,
        openrouter_api_keys=[],
        openrouter_api_keys_file=None,
        huggingface_api_keys=[],
        huggingface_api_keys_file=None,
        gemini_api_keys=[],
        gemini_api_keys_file=None,
        tavily_api_keys=[],
        tavily_api_keys_file=None,
        # scripted LLM tests would lose their first reply to the classifier; tests/unit/test_scope.py turns it on
        scope_guard="prompt",
        nahb_keys=[SecretStr(TEST_NAHB_KEY)],
        nahb_keys_file=None,
        local_llm_base_url=None,
        local_llm_vision=False,  # backend/.env may enable it for the user's proxy
        scene_url=None,
        # V1-V3 routing (catalogue, Tier 2, chat); the voice agent's tests turn it on (tests/unit/test_voice_agent.py)
        voice_agent="off",
        # the services a developer runs beside the app; a test that needs one sets its own
        vision_url=None,
        study_url=None,
        voice_url=None,
        static_dir=tmp_path / "no-frontend",
        rate_limit_per_minute=0,
    )


@pytest.fixture
def seeded_store(cyme_result: CymeImportResult) -> MemoryStore:
    return MemoryStore(
        document=NahbDocument(
            hierarchy=cyme_result.hierarchy, networks=cyme_result.networks, equipment=cyme_result.library
        )
    )


@pytest.fixture
def services(test_settings: Settings, seeded_store: MemoryStore) -> Services:
    return build_services(test_settings, seeded_store)


@pytest.fixture
def cim_export(tmp_path: Path) -> Path:
    """Folder with a synthetic CIM terminal export (combined.csv)."""
    return write_cim_export(tmp_path)
