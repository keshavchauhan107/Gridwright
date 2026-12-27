"""A small PNG writer for 8-bit RGB pictures (elevation tiles need no imaging library)."""

from __future__ import annotations

import struct
import zlib

import numpy as np
from numpy.typing import NDArray


def write_png(rgb: NDArray[np.uint8]) -> bytes:
    height, width, _ = rgb.shape
    # Every row as the difference to the row above (filter 2): neighbouring heights are alike, so it packs well.
    rows = np.zeros((height, 1 + width * 3), dtype=np.uint8)
    flat = rgb.reshape(height, width * 3)
    rows[0, 1:] = flat[0]
    rows[1:, 0] = 2
    rows[1:, 1:] = flat[1:] - flat[:-1]  # modulo 256, as the format wants

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = zlib.compress(rows.tobytes(), 6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", body) + chunk(b"IEND", b"")
