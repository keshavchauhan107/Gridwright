# ADR 0013: `.nahb` files are sealed with a server-held key

Status: accepted (2026-11-15). Amends [ADR 0002](0002-nahb-zip-container.md).

## Context
ADR 0002 made `.nahb` a plain ZIP of JSON. Anyone could rename a file to `.zip` and read or change every network,
equipment record and diagram in it. The product owner wants `.nahb` files to open only in Gridwright, with no
password for users to type, and decided that plain (unencrypted) files are no longer accepted.

## Decision
- A `.nahb` file is a **sealed container**: a short header followed by the ADR 0002 ZIP encrypted with
  **AES-256-GCM** (`cryptography` library). The ZIP layout, manifest, checksums and reader limits are unchanged; they
  now apply to the decrypted plaintext.

  ```
  "NAHB" | version 2 | algorithm 1 | key-id length n | key id (n bytes) | nonce (12) | ciphertext + tag (16)
  ```

  The header up to the key id is authenticated as associated data. Any changed byte makes the file unreadable.
  Every write uses a fresh random nonce.
- **The key stays on the server.** Settings `GRIDWRIGHT_NAHB_KEYS` / `GRIDWRIGHT_NAHB_KEYS_FILE` hold entries
  `<id>:<base64url of 32 bytes>`. The first entry seals new files. The others still open older files, which allows
  key rotation. Users never see a key or a password: the server seals on export and opens on import.
- **Plain ZIP files are refused** everywhere (REST import and validate, workspace file, CLI). The only exception is
  `gridwright nahb seal`, an operator command that validates a legacy plain file and seals it in place.
- CLI: `gridwright nahb keygen` (new active key, prepended to `backend/secrets/nahb_keys.txt`), `gridwright nahb seal`
  (convert legacy files or re-seal with the active key) and `gridwright nahb unpack` (decrypt to a plain ZIP for
  debugging; the app will not open that output).
- HTTP downloads use the media type `application/vnd.nahb`. The inner `mimetype` entry stays
  `application/vnd.nahb+zip`.

## Alternatives considered
- **Key compiled into the code**: any copy of the software opens any file, but anyone with the Python source can
  extract the key. It stops casual unzipping only.
- **Password per file** (scrypt/Argon2): strong and portable, but the product owner rejected passwords.
- **Organisation key pairs**: separates clients' files from each other. This can come later on top of the same header
  (a new algorithm id).
- **Machine-bound keys** (DPAPI/TPM): too strict for a web server.

## Consequences
- Renaming to `.zip` no longer works, nothing readable leaks, and tampering is detected. A file opens only on servers
  that hold its key.
- **Losing every key makes every `.nahb` file unreadable.** The key file must be backed up outside the repository.
- Files are no longer inspectable or diffable with ordinary tools (the reason ADR 0002 chose a plain ZIP).
  `gridwright inspect` and `gridwright nahb unpack` need the key.
- Sealed bytes differ on every write. Only the plaintext is deterministic.
- The same data still leaves the server in readable form through the CIM XML, CIM JSON, GeoJSON and network JSON
  routes. Protecting the data itself, and not only the file, needs access control on those routes (RBAC/JWT is still
  open, phase 8).
