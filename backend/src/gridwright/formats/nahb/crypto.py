"""Sealed ``.nahb`` container: the ZIP of JSON documents encrypted with a server-held key (ADR 0013).

Layout of a sealed file (all integers unsigned, one byte)::

    offset  size  field
    0       4     magic ``b"NAHB"``
    4       1     container version (``2``; version 1 was the plain ZIP, no longer accepted)
    5       1     algorithm (``1`` = AES-256-GCM)
    6       1     key-id length ``n`` (1..32)
    7       n     key id, ASCII ``[A-Za-z0-9_-]``
    7+n     12    nonce (random per file)
    19+n    ...   ciphertext of the inner ZIP followed by the 16-byte GCM tag

The header bytes before the nonce are authenticated as associated data, so changing any byte of the file
(header, ciphertext or tag) makes it unreadable. Keys never leave the server: they come from
``GRIDWRIGHT_NAHB_KEYS`` / ``GRIDWRIGHT_NAHB_KEYS_FILE`` (``<id>:<base64url of 32 bytes>``, first one active).
Files sealed with an older key keep opening as long as that key stays in the key ring.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from gridwright.core.errors import FileFormatError

if TYPE_CHECKING:
    from gridwright.config import Settings

MAGIC = b"NAHB"
CONTAINER_VERSION = 2
ALG_AES_256_GCM = 1
NONCE_BYTES = 12
TAG_BYTES = 16
KEY_BYTES = 32
_KEY_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_ZIP_MAGIC = b"PK\x03\x04"

NO_KEY_MESSAGE = (
    "No .nahb encryption key is configured: set GRIDWRIGHT_NAHB_KEYS or GRIDWRIGHT_NAHB_KEYS_FILE "
    "(create a key with `gridwright nahb keygen`)"
)


class NahbKeyError(FileFormatError):
    """The key ring is missing, malformed, or lacks the key a file was sealed with."""


@dataclass(frozen=True)
class NahbKeyring:
    """Ordered ``key id -> 32-byte key`` map; the first entry seals new files."""

    keys: tuple[tuple[str, bytes], ...]

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for kid, key in self.keys:
            if not _KEY_ID.match(kid):
                raise NahbKeyError(f"Invalid .nahb key id {kid!r} (1-32 of A-Z a-z 0-9 _ -)")
            if len(key) != KEY_BYTES:
                raise NahbKeyError(f".nahb key {kid!r} must be {KEY_BYTES} bytes, got {len(key)}")
            if kid in seen:
                raise NahbKeyError(f"Duplicate .nahb key id {kid!r}")
            seen.add(kid)

    @property
    def active(self) -> tuple[str, bytes]:
        if not self.keys:
            raise NahbKeyError(NO_KEY_MESSAGE)
        return self.keys[0]

    def get(self, kid: str) -> bytes:
        for k, key in self.keys:
            if k == kid:
                return key
        if not self.keys:
            raise NahbKeyError(NO_KEY_MESSAGE)
        raise NahbKeyError(
            f"This .nahb file was sealed with key {kid!r}, which this server does not have",
            details={"key_id": kid},
        )

    @classmethod
    def parse(cls, entries: list[str]) -> NahbKeyring:
        """Parse ``<id>:<base64url key>`` entries (blank entries ignored)."""
        keys: list[tuple[str, bytes]] = []
        for raw in entries:
            entry = raw.strip()
            if not entry:
                continue
            kid, sep, encoded = entry.partition(":")
            if not sep:
                raise NahbKeyError("A .nahb key must look like <id>:<base64url of 32 bytes>")
            try:
                key = base64.urlsafe_b64decode(encoded.strip() + "=" * (-len(encoded.strip()) % 4))
            except (binascii.Error, ValueError) as exc:
                raise NahbKeyError(f".nahb key {kid.strip()!r} is not valid base64url") from exc
            keys.append((kid.strip(), key))
        return cls(tuple(keys))

    @classmethod
    def from_settings(cls, settings: Settings) -> NahbKeyring:
        return cls.parse([k.get_secret_value() for k in settings.nahb_keys])


def generate_key_entry(kid: str) -> str:
    """A new ``<id>:<base64url>`` key entry for the key file."""
    if not _KEY_ID.match(kid):
        raise NahbKeyError(f"Invalid .nahb key id {kid!r} (1-32 of A-Z a-z 0-9 _ -)")
    return f"{kid}:{base64.urlsafe_b64encode(secrets.token_bytes(KEY_BYTES)).decode().rstrip('=')}"


def default_keyring() -> NahbKeyring:
    from gridwright.config import get_settings

    return NahbKeyring.from_settings(get_settings())


def _header(kid: str) -> bytes:
    encoded = kid.encode("ascii")
    return MAGIC + bytes([CONTAINER_VERSION, ALG_AES_256_GCM, len(encoded)]) + encoded


def is_sealed(data: bytes) -> bool:
    return data[:4] == MAGIC


def is_plain_zip(data: bytes) -> bool:
    return data[:4] == _ZIP_MAGIC


def seal(plain: bytes, keyring: NahbKeyring | None = None) -> bytes:
    """Encrypt an inner ZIP with the active key."""
    kid, key = (keyring or default_keyring()).active
    header = _header(kid)
    nonce = os.urandom(NONCE_BYTES)
    return header + nonce + AESGCM(key).encrypt(nonce, plain, header)


def sealed_key_id(data: bytes) -> str:
    """The key id in a sealed file's header (validates the header)."""
    if not is_sealed(data):
        if is_plain_zip(data):
            raise FileFormatError(
                "Unencrypted .nahb files are not accepted; only files sealed by Gridwright can be opened"
            )
        raise FileFormatError("Not a .nahb file")
    if len(data) < 7:
        raise FileFormatError("Truncated .nahb file")
    version, alg, n = data[4], data[5], data[6]
    if version != CONTAINER_VERSION:
        raise FileFormatError(f"Unsupported .nahb container version {version}")
    if alg != ALG_AES_256_GCM:
        raise FileFormatError(f"Unsupported .nahb encryption algorithm {alg}")
    if not 1 <= n <= 32 or len(data) < 7 + n + NONCE_BYTES + TAG_BYTES:
        raise FileFormatError("Truncated or malformed .nahb header")
    kid = data[7 : 7 + n].decode("ascii", "replace")
    if not _KEY_ID.match(kid):
        raise FileFormatError("Malformed .nahb key id")
    return kid


def unseal(data: bytes, keyring: NahbKeyring | None = None) -> bytes:
    """Decrypt a sealed file back to its inner ZIP. Plain ZIPs and tampered files are refused."""
    kid = sealed_key_id(data)
    key = (keyring or default_keyring()).get(kid)
    split = 7 + len(kid)
    header, nonce, body = data[:split], data[split : split + NONCE_BYTES], data[split + NONCE_BYTES :]
    try:
        return AESGCM(key).decrypt(nonce, body, header)
    except InvalidTag as exc:
        raise FileFormatError("The .nahb file is damaged or was modified outside Gridwright") from exc
