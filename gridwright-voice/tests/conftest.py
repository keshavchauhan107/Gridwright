"""Fixtures shared by the tests. Helpers and synthetic audio live in ``synth.py``."""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from gridwright_voice.config import Settings
from gridwright_voice.stt import FakeStt
from synth import EventLog, make_settings, validator


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def fake_stt() -> FakeStt:
    return FakeStt(text="switch to schematic")


@pytest.fixture(scope="session")
def server_event_validator() -> Draft202012Validator:
    return validator("stream-events.schema.json", "ServerEvent")


@pytest.fixture(scope="session")
def client_message_validator() -> Draft202012Validator:
    return validator("stream-events.schema.json", "ClientMessage")


@pytest.fixture(scope="session")
def transcription_validator() -> Draft202012Validator:
    return validator("transcription.schema.json", "Verbose")


@pytest.fixture(scope="session")
def error_body_validator() -> Draft202012Validator:
    return validator("transcription.schema.json", "Error")


@pytest.fixture
def event_log(server_event_validator: Draft202012Validator) -> EventLog:
    return EventLog(server_event_validator)
