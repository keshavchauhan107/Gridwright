"""Application settings. Every value can be set through an environment variable prefixed ``GRIDWRIGHT_``."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from gridwright.geo.crs import CYME_INDIA_LCC_PROJ

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent  # repository root
# Default database: a SQLite file next to the other local data. Set GRIDWRIGHT_DATABASE_URL to use PostgreSQL.
DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///" + (BACKEND_DIR / "var" / "gridwright.db").as_posix()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GRIDWRIGHT_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- application -------------------------------------------------------------------
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = False
    host: str = "127.0.0.1"
    port: int = 8010
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:4200"])

    # --- database ----------------------------------------------------------------------
    # The system of record for everything: hierarchy, networks, equipment library, edit history, chat threads,
    # long-term memory, the design profile and the Graph RAG knowledge base. Default: a SQLite file
    # (backend/var/gridwright.db); a postgresql:// URL uses PostgreSQL. Set it to an empty value for the
    # database-less workspace mode (everything in workspace.nahb + JSON files; used by tests and start.ps1 -Local).
    database_url: SecretStr | None = SecretStr(DEFAULT_DATABASE_URL)
    database_schema: str = Field(
        default="gridplan", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}$"
    )  # PostgreSQL only
    database_auto_migrate: bool = True  # create/upgrade the tables on startup
    db_pool_size: int = 10
    # A liveness ping costs one extra round trip on every checkout (~0.5-0.8 s to a remote cloud database),
    # so it is off by default; connections are instead replaced once older than ``db_pool_recycle_s``.
    db_pool_pre_ping: bool = False
    db_pool_recycle_s: int = 300
    db_echo: bool = False

    # --- workspace file (import/export; the store itself in database-less mode) ----------------
    workspace_file: Path = BACKEND_DIR / "var" / "workspace.nahb"
    auto_import_cyme: bool = True  # empty workspace: import EQP.mdb + NET.mdb from training data
    auto_import_cim: bool = True  # first start: import the CIM reference feeders from training data/CIM

    # --- .nahb encryption (ADR 0013) ------------------------------------------------------
    # Every .nahb file is sealed with AES-256-GCM. Entries are ``<id>:<base64url of 32 bytes>``; the first seals
    # new files, the others only open older files (key rotation). Create one with ``gridwright nahb keygen``.
    # Losing every key makes every .nahb file unreadable: back the key file up.
    nahb_keys: Annotated[list[SecretStr], NoDecode] = Field(default_factory=list)
    nahb_keys_file: Path | None = None  # one entry per line, ``#`` comments; relative to backend/

    # --- LLM (OpenRouter) --------------------------------------------------------------
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_api_keys: Annotated[list[SecretStr], NoDecode] = Field(default_factory=list)
    # One key per line, ``#`` starts a comment; merged with openrouter_api_keys. Relative to backend/.
    openrouter_api_keys_file: Path | None = None
    llm_model_planner: str = "~anthropic/claude-sonnet-latest"
    llm_model_fast: str = "openai/gpt-4.1-mini"
    llm_model_vision: str | None = None  # reads hand-drawn SLDs; the planner model when unset
    llm_fallback_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["anthropic/claude-sonnet-4.6", "openai/gpt-4.1"]
    )
    # Free OpenRouter models (no credit needed; ~50 requests/day per account without purchased credit). When
    # OpenRouter answers 402 (credit used up), the same key is asked again at once with these, without a cooldown.
    # Checked 2026-12-07: both answer and call tools; empty = no free fallback.
    llm_free_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter/free"]
    )
    llm_free_models_vision: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["nvidia/nemotron-3.5-super-vl:free", "openrouter/free"]
    )
    # The voice agent's model (role "voice", docs/voice-agent.md): it hears the utterance audio, so it must take
    # audio input. The only free one on OpenRouter on 2026-12-25.
    llm_model_voice: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
    # The voice agent once there is a transcript (role "voice_text"): it only reads, so the free model that picks the
    # tools best (2026-12-26, tuning set, text: 92 % against the omni model's 86 %).
    llm_model_voice_text: str = "nvidia/nemotron-3.5-super-vl:free"
    # What the voice agent sees with (role "voice_look"): a picture of the map or the diagram, when it asks for one. At
    # most three models, tried in this order; empty: it never asks. Free endpoints for pictures are often busy
    # (2026-12-27: one answer in twelve requests); the agent then goes by what the app knows.
    llm_models_voice_look: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "google/gemma-4-26b-a4b-it:free",
        ]
    )
    # Reasoning per role, sent to OpenRouter as ``reasoning.enabled``; None = the model's default. Voice must be
    # quick: with reasoning on, the free omni model was slower and dropped an action (voice-agent.md section 2).
    llm_reasoning_planner: bool | None = None
    llm_reasoning_fast: bool | None = None
    llm_reasoning_vision: bool | None = None
    llm_reasoning_voice: bool | None = False
    llm_reasoning_voice_text: bool | None = False
    llm_reasoning_voice_look: bool | None = False
    # Free models only: every model that is not free (an OpenRouter id without ":free", any Gemini or Hugging Face
    # model; a local server counts as free) is dropped from every role, the fallbacks and the chat's model picker,
    # and a role left without a model fails with a clear error instead of calling a paid model.
    llm_free_only: bool = False
    # Budget guard for free OpenRouter models, counted per key (OpenRouter allows 20 requests a minute, and 50 a day,
    # or 1,000 a day once the account has bought $10). 0 = no limit. A call waits at most llm_free_wait_seconds for
    # a slot in the minute, else it fails at once with "free allowance used up".
    llm_free_rpm: int = 18
    llm_free_rpd: int = 1000
    llm_free_wait_seconds: float = 5.0
    # What each OpenRouter model accepts (input types, tools, JSON schema), read from OpenRouter's model list and
    # cached next to the workspace (var/llm-models.json); 0 = never read it (nothing is filtered).
    llm_capabilities_ttl_hours: float = 24.0
    # --- Hugging Face Inference Providers: fallback when OpenRouter fails ------------------
    # Used after OpenRouter (bad keys, no credit, outage, rejected request) or alone when it has no keys.
    huggingface_base_url: str = "https://router.huggingface.co/v1"
    huggingface_api_keys: Annotated[list[SecretStr], NoDecode] = Field(default_factory=list)
    huggingface_api_keys_file: Path | None = None  # one key per line, like openrouter_api_keys_file
    huggingface_model_planner: str = "moonshotai/Kimi-K3"
    huggingface_model_fast: str = "openai/gpt-oss-120b"
    huggingface_model_vision: str = "Qwen/Qwen3.5-397B-A17B"  # Qwen-VL boxes use the same 0-1000 grid
    huggingface_fallback_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["Qwen/Qwen3.8-27B"]  # images, tools and JSON output
    )
    # --- Google Gemini (AI Studio key, OpenAI-compatible endpoint): after OpenRouter and local by default ---
    # Each role lists its models in order (comma-separated); the free tier limits every model separately, so a
    # rate-limited model hands over to the next one in the list.
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_api_keys: Annotated[list[SecretStr], NoDecode] = Field(default_factory=list)
    gemini_api_keys_file: Path | None = None  # one key per line, like openrouter_api_keys_file
    # Agent turns: tool calling and multi-step planning.
    gemini_models_planner: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
        ]
    )
    # Free-tier key, 2026-10-28: gemini-2.5-* answer 404 (closed to new users) and the pro models 429 (no free
    # quota), so every list holds flash models only.
    # Short jobs (thread summaries): cheap and quick.
    gemini_models_fast: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.6-flash",
        ]
    )
    # SLD reading: images, boxes and long JSON output.
    gemini_models_vision: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
        ]
    )
    gemini_reasoning_effort: str | None = "low"  # none|minimal|low|medium|high; blank = the model's default
    # Thinking tokens count against the output cap, so Gemini calls get at least this many (free tier: no cost).
    gemini_min_max_tokens: int = 8192
    # --- self-hosted OpenAI-compatible server (llama.cpp, vLLM, Ollama): after OpenRouter by default ---
    relay_url: str | None = None  # opt-in text summaries through Gridwright Relay
    relay_api_key: SecretStr | None = None
    relay_timeout_seconds: float = 35.0
    local_llm_base_url: str | None = None  # e.g. http://localhost:8080/v1
    local_llm_model: str = "local"  # llama.cpp serving one model answers whatever name is sent
    local_llm_api_key: SecretStr | None = None  # llama.cpp ``--api-key``; unset = no auth
    local_llm_vision: bool = False  # the model reads images (otherwise vision calls skip it)
    local_llm_timeout_seconds: float = 600.0  # CPU inference is slow
    # Order in which the configured providers are tried (comma-separated). OpenRouter first since 2026-12-07: the
    # free Gemini tier kept answering 503 or hanging for the full timeout, and the local server is often offline.
    llm_provider_order: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["openrouter", "local", "gemini", "huggingface"]
    )
    llm_connect_timeout_seconds: float = 3.0  # an LLM server that does not accept the connection fails fast
    llm_unreachable_skip_seconds: float = 60.0  # a provider that could not be reached is skipped this long
    llm_timeout_seconds: float = 90.0
    llm_max_retries: int = 3
    llm_key_cooldown_seconds: float = 60.0
    llm_max_agent_steps: int = 12
    llm_temperature: float = 0.1
    llm_max_tokens: int = 4096  # output cap per completion
    embedding_model: str | None = (
        None  # OpenAI-compatible embeddings model; local hashing embedder when unset
    )
    embedding_base_url: str | None = None

    # --- training data / knowledge ------------------------------------------------------
    training_data_dir: Path = PROJECT_DIR / "training data"
    knowledge_dir: Path = PROJECT_DIR / "knowledge"
    cyme_source_crs: str = CYME_INDIA_LCC_PROJ

    # --- maps (OpenStreetMap services) ---------------------------------------------------
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    osrm_url: str = "https://router.project-osrm.org"
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    # Nominatim's policy needs an identifying User-Agent; production should add an organisation contact.
    osm_user_agent: str = "Gridwright/0.1 (+https://gridplan.local/about)"
    photon_url: str = "https://photon.komoot.io"  # fallback geocoder (OSM data, no key)
    # Limit place search to these countries (ISO 3166 codes, "br" or "in,np"); empty: everywhere, nearest first
    geocode_countries: str = ""
    geo_offline: bool = False  # tests / air-gapped: never call public map services
    http_timeout_seconds: float = 20.0

    # --- web search (agents' web_search tool; gridwright.services.web_search) ----------------
    # Tavily (https://tavily.com, search API for LLM agents; free plan 1,000 searches a month). Keys rotate like the
    # LLM keys; one that is rate-limited or out of quota cools down. Without a key the tool answers that web
    # search is not configured (unless the DuckDuckGo fallback below is on).
    tavily_api_keys: Annotated[list[SecretStr], NoDecode] = Field(default_factory=list)
    tavily_api_keys_file: Path | None = None  # one key per line, ``#`` comments; relative to backend/
    web_search_enabled: bool = True
    # DuckDuckGo's HTML page, no key: unofficial, and it answers automated clients with a bot check (seen
    # 2026-12-21 on the first request), so it is off by default. Turn on only where it is known to answer.
    web_search_duckduckgo_fallback: bool = False
    web_search_depth: Literal["basic", "advanced"] = "basic"  # Tavily: advanced costs 2 credits a search
    web_search_max_results: int = 5
    web_search_timeout_seconds: float = 15.0
    web_search_key_cooldown_seconds: float = 300.0

    # --- scope guard (gridwright.agents.scope): the agent answers only questions about its domain ---------
    # classifier: prompt rule + a fast-model check before the agents (default); prompt: the prompt rule only;
    # off: no restriction. Questions with domain words skip the check (no extra model call).
    scope_guard: Literal["classifier", "prompt", "off"] = "classifier"
    scope_domain: str | None = (
        None  # what is in scope, in plain words; agents.scope.DEFAULT_DOMAIN when unset
    )
    scope_label: str = (
        "electricity distribution, the power sector and this planning platform"  # in the refusal
    )

    # --- security ------------------------------------------------------------------------
    api_keys: Annotated[list[SecretStr], NoDecode] = Field(default_factory=list)  # empty = auth disabled
    rate_limit_per_minute: int = 1200

    # --- frontend ------------------------------------------------------------------------
    static_dir: Path = PROJECT_DIR / "frontend" / "dist" / "gridwright" / "browser"

    # --- files -------------------------------------------------------------------------
    max_upload_mb: int = 512

    # --- hand-drawn SLD import (docs/sld-sketch-import.md) -------------------------------
    sketch_max_file_mb: int = 15
    # Sheets larger than this are read as overlapping tiles (in parallel; each call sees its part at full
    # resolution and has its own output limit, so busy boards are not cut off). 0 = always the whole page.
    sketch_vlm_tile_px: int = 1200
    sketch_vlm_max_tokens: int = 16000  # output cap of the reading call (the reply is streamed)
    sketch_verify_pass: bool = False  # second vision call that lists missed or doubtful items (costs tokens)
    # gridwright-vision service (``gridwright-vision serve``): drawings made by the platform (its PNG/SVG exports, screenshots of
    # the SLD editor) are read exactly there; unset = every drawing goes to the sketch import
    vision_url: str | None = None
    vision_timeout_seconds: float = 300.0
    # Gridwright Study service (``gridwright-study serve``, gridwright-study/): OpenDSS studies and what-if scenarios. Unset = the study
    # tools answer that the service is not configured.
    study_url: str | None = None
    study_api_key: str | None = None
    study_sync_wait: float = 25.0  # a tool waits this long for a result, then returns the study id
    study_timeout_seconds: float = 30.0  # per HTTP call
    # Gridwright 3D service (``gridwright-3d serve``, gridwright-3d/): scenes and ground of the 3D view.
    # Unset = the app has no 3D view.
    scene_url: str | None = None  # e.g. http://localhost:8097
    scene_api_key: SecretStr | None = None  # sent as X-API-Key when the service has GRIDWRIGHT_3D_API_KEY set
    scene_timeout_seconds: float = 60.0  # per HTTP call; the browser asks again for a scene still being built
    # Gridwright Voice service (``gridwright-voice serve``, gridwright-voice/, docs/voice-control.md): speech to text for voice
    # control. Unset or unreachable = the browser's own speech recognition; commands are routed here either way.
    voice_url: str | None = None  # e.g. http://localhost:8096
    voice_api_key: SecretStr | None = (
        None  # sent as X-API-Key when the service has GRIDWRIGHT_VOICE_API_KEY set
    )
    voice_timeout_seconds: float = 5.0  # opening the stream; the health check uses at most 1.5 s
    voice_language: str = "en"  # en | hi | auto, sent to Gridwright Voice at the start of each stream
    # Confidence gate (docs/voice-control.md section 6): a Gridwright Voice final with no_speech_prob above the first or
    # avg_logprob below the second is unreliable; its control and chat decisions become "Did you say ...?".
    voice_no_speech_max: float = 0.6
    voice_logprob_min: float = -1.0
    # Tier 2 (gridwright.voice.intent): what the catalogue's patterns do not match is offered to the fast model, which
    # may pick a catalogue command ("close the chatbot panel" -> panel.close chat); its slots are checked by the Tier 1
    # resolvers. Needs an LLM. Off, or slow/unreachable: the sentence goes to the chat as before.
    voice_intent_model: bool = True
    voice_intent_timeout_seconds: float = 6.0
    voice_intent_max_words: int = 25  # longer sentences are work for the agents: straight to the chat
    # Voice agent (V4, docs/voice-agent.md): an LLM (role "voice", GRIDWRIGHT_LLM_MODEL_VOICE) decides what each
    # utterance means and answers with checked tool calls; the catalogue is the fallback. llm_first: every utterance
    # goes to it (control words such as "confirm" or "stop listening" stay with the catalogue); cost_saver: an exact
    # catalogue match skips the model; off: V1-V3 routing (catalogue, Tier 2, chat). Needs an LLM.
    voice_agent: Literal["llm_first", "cost_saver", "off"] = "llm_first"
    # The agent hears the audio as soon as the speaker stops, and an answer that only changes the view is applied
    # without waiting for Whisper (it takes 1-8 s on a laptop CPU); the transcript then confirms it, or corrects it
    # when it is an exact catalogue command. Costs one request per utterance, also in cost_saver mode. false: every
    # decision waits for the transcript, and cost_saver asks the model only when the catalogue does not match.
    voice_agent_early: bool = True
    voice_agent_send_audio: bool = True  # the utterance audio goes with each call to a model that takes audio
    voice_agent_timeout_seconds: float = 12.0  # a slower answer falls back to the catalogue
    # No answer after this long: the same request goes again and the first answer wins (free endpoints stall now and
    # then for many seconds; most answers take about a second). 0 = off.
    voice_agent_hedge_seconds: float = 3.0
    voice_agent_recent_turns: int = 4  # earlier utterances and what was done, sent to the model as "Recent"
    # Drawing by voice: a change to equipment that was there before is read back first and made on "yes". What was drawn
    # by voice in the same conversation is changed at once ("undo" takes it back). Removing is always read back.
    voice_agent_confirm_changes: bool = True
    # How often the model may go on after looking something up ("select the biggest transformer"): 1 = never.
    voice_agent_max_steps: int = 3
    # A picture of the screen goes to the llm_models_voice_look when a question needs one ("what is around the feeder?").
    voice_agent_look: bool = True
    voice_agent_look_timeout_seconds: float = 15.0
    # The camera: the user turns it on in the browser, with a button or in words, and shows something to it. A drawing on
    # paper goes to the sketch import, a picture of anything else to the llm_models_voice_look. Nothing leaves the browser
    # until something is asked. false: no camera button, and the agent knows of no camera.
    voice_agent_camera: bool = True
    # The app answers aloud (V4.6): the browser reads what it is told with the voice of Gridwright Voice, or its own when
    # that has none, and stops when the user talks. The user switches it with a button or in words. false: never aloud.
    voice_replies: bool = True

    @field_validator(
        "database_url",
        "relay_url",
        "relay_api_key",
        "local_llm_base_url",
        "local_llm_api_key",
        "gemini_reasoning_effort",
        "vision_url",
        "study_url",
        "study_api_key",
        "scene_url",
        "scene_api_key",
        "voice_url",
        "voice_api_key",
        "llm_reasoning_planner",
        "llm_reasoning_fast",
        "llm_reasoning_vision",
        "llm_reasoning_voice",
        "llm_reasoning_voice_text",
        "llm_reasoning_voice_look",
        mode="before",
    )
    @classmethod
    def _blank_url(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @field_validator(
        "openrouter_api_keys",
        "huggingface_api_keys",
        "api_keys",
        "llm_fallback_models",
        "huggingface_fallback_models",
        "gemini_api_keys",
        "gemini_models_planner",
        "gemini_models_fast",
        "gemini_models_vision",
        "nahb_keys",
        "tavily_api_keys",
        "llm_provider_order",
        "llm_free_models",
        "llm_free_models_vision",
        "llm_models_voice_look",
        mode="before",
    )
    @classmethod
    def _split_keys(cls, value: object) -> object:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @field_validator(
        "openrouter_api_keys_file",
        "huggingface_api_keys_file",
        "gemini_api_keys_file",
        "nahb_keys_file",
        "tavily_api_keys_file",
        mode="before",
    )
    @classmethod
    def _blank_path(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _load_key_files(self) -> Settings:
        _merge_key_file(
            self.openrouter_api_keys_file, self.openrouter_api_keys, "GRIDWRIGHT_OPENROUTER_API_KEYS_FILE"
        )
        _merge_key_file(
            self.huggingface_api_keys_file, self.huggingface_api_keys, "GRIDWRIGHT_HUGGINGFACE_API_KEYS_FILE"
        )
        _merge_key_file(self.gemini_api_keys_file, self.gemini_api_keys, "GRIDWRIGHT_GEMINI_API_KEYS_FILE")
        _merge_key_file(self.nahb_keys_file, self.nahb_keys, "GRIDWRIGHT_NAHB_KEYS_FILE")
        _merge_key_file(self.tavily_api_keys_file, self.tavily_api_keys, "GRIDWRIGHT_TAVILY_API_KEYS_FILE")
        return self

    @property
    def database_enabled(self) -> bool:
        return self.database_url is not None

    @property
    def database_is_sqlite(self) -> bool:
        return self.database_url is not None and self.database_url.get_secret_value().startswith("sqlite")

    @property
    def llm_enabled(self) -> bool:
        return bool(
            self.local_llm_base_url
            or self.gemini_api_keys
            or self.openrouter_api_keys
            or self.huggingface_api_keys
        )

    @property
    def llm_providers(self) -> list[str]:
        """Configured LLM providers in the order they are tried (``llm_provider_order``; unlisted ones go last)."""
        configured = [
            name
            for name, keys in (
                ("local", self.local_llm_base_url),
                ("gemini", self.gemini_api_keys),
                ("openrouter", self.openrouter_api_keys),
                ("huggingface", self.huggingface_api_keys),
            )
            if keys
        ]
        order = [p.strip().lower() for p in self.llm_provider_order]
        return sorted(configured, key=lambda n: order.index(n) if n in order else len(order))


def _merge_key_file(path: Path | None, keys: list[SecretStr], variable: str) -> None:
    """Append the keys in ``path`` (one per line, ``#`` comments) that are not in ``keys`` yet."""
    if path is None:
        return
    if not path.is_absolute():
        path = BACKEND_DIR / path
    if not path.is_file():
        raise ValueError(f"{variable} not found: {path}")
    seen = {k.get_secret_value() for k in keys}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key = line.split("#", 1)[0].strip()
        if key and key not in seen:
            seen.add(key)
            keys.append(SecretStr(key))


@lru_cache
def get_settings() -> Settings:
    return Settings()
