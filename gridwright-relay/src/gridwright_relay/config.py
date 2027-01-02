import os
import tomllib
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, PositiveInt, model_validator

PROVIDERS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "groq": "https://api.groq.com/openai/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Pool(Strict):
    rpm: PositiveInt
    rpd: PositiveInt
    concurrency: PositiveInt = 1
    max_pending: int = Field(default=0, ge=0, le=1000)
    tpm: PositiveInt | None = None
    tpd: PositiveInt | None = None


class Route(Strict):
    provider: Literal["compatible", "gemini", "groq", "nvidia", "openrouter"] = "compatible"
    streaming: bool = False
    images: bool = False
    audio: bool = False
    url: HttpUrl
    model: str = Field(min_length=1)
    pool: str
    keys: list[str] = Field(default_factory=list)
    remote: bool = False
    free: bool = False

    @model_validator(mode="before")
    @classmethod
    def provider_defaults(cls, data: object) -> object:
        if (
            isinstance(data, dict)
            and isinstance(provider := data.get("provider"), str)
            and provider in PROVIDERS
        ):
            return {"url": PROVIDERS[provider], "remote": True, **data}
        return data

    @model_validator(mode="after")
    def check_url(self) -> Self:
        if self.provider in PROVIDERS and str(self.url).rstrip("/") != PROVIDERS[self.provider]:
            raise ValueError("Named providers require their canonical endpoint")
        if self.url.username or self.url.password or self.url.query or self.url.fragment:
            raise ValueError("Use a clean API base URL")
        if self.remote:
            if self.url.scheme != "https" or not self.keys:
                raise ValueError("Remote routes require HTTPS and key references")
        elif self.url.host not in {"127.0.0.1", "[::1]"}:
            raise ValueError("Local routes must use a loopback IP")
        if len(set(self.keys)) != len(self.keys) or any(not k.startswith("RELAY_KEY_") for k in self.keys):
            raise ValueError("Use distinct RELAY_KEY_ environment variable names")
        return self


Priority = Literal["realtime", "interactive", "background"]


class Profile(Strict):
    strategy: Literal["ordered", "adaptive"] = "ordered"
    routes: list[str] = Field(min_length=1)
    local_only: bool = True
    max_output: PositiveInt = 512
    deadline: PositiveInt = 30
    priority: Priority = "interactive"
    queue_wait_ms: int = Field(default=0, ge=0)


class Config(Strict):
    pools: dict[str, Pool] = Field(min_length=1)
    routes: dict[str, Route] = Field(min_length=1)
    profiles: dict[str, Profile] = Field(min_length=1)
    max_attempts: int = Field(default=2, ge=1, le=8)
    free_only: bool = True

    @model_validator(mode="after")
    def references(self) -> Self:
        for route in self.routes.values():
            if route.pool not in self.pools:
                raise ValueError("Unknown pool")
        for profile in self.profiles.values():
            for name in profile.routes:
                if name not in self.routes:
                    raise ValueError("Unknown route")
                route = self.routes[name]
                if route.remote and (profile.local_only or (self.free_only and not route.free)):
                    raise ValueError("Remote route violates local or free policy")
        return self


def load(path: Path) -> Config:
    cfg = Config.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
    for route in cfg.routes.values():
        if any(not os.getenv(key) for key in route.keys):
            raise ValueError("Missing upstream credentials")
    return cfg
