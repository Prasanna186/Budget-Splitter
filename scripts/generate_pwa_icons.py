from __future__ import annotations

import struct
import zlib
from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "src" / "expense_splitter" / "web"


def chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def render(size: int) -> bytes:
    radius = size * 0.225
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            near_x = min(max(x, radius), size - 1 - radius)
            near_y = min(max(y, radius), size - 1 - radius)
            inside = (x - near_x) ** 2 + (y - near_y) ** 2 <= radius**2
            t = min(1.0, max(0.0, (x + y) / (2 * size)))
            bg = (int(23 + 23 * t), int(74 + 64 * t), int(55 + 41 * t), 255)
            if not inside:
                rgba = (0, 0, 0, 0)
            else:
                # Draw a bold, block style B with clear counters.
                white = (x >= .275 * size and x <= .69 * size and
                         ((.18 * size <= y <= .29 * size) or
                          (.445 * size <= y <= .555 * size) or
                          (.71 * size <= y <= .82 * size) or
                          (.275 * size <= x <= .38 * size and .18 * size <= y <= .82 * size) or
                          (.58 * size <= x <= .69 * size and .25 * size <= y <= .49 * size) or
                          (.60 * size <= x <= .71 * size and .51 * size <= y <= .77 * size)))
                hole = ((.38 * size < x < .57 * size and .30 * size < y < .43 * size) or
                        (.38 * size < x < .59 * size and .57 * size < y < .69 * size))
                coin = (x - .77 * size) ** 2 + (y - .77 * size) ** 2 <= (.078 * size) ** 2
                plus = coin and (abs(x - .77 * size) < .009 * size or abs(y - .77 * size) < .009 * size)
                if plus:
                    rgba = (36, 77, 57, 255)
                elif coin:
                    rgba = (243, 200, 120, 255)
                elif white and not hole:
                    rgba = (255, 255, 255, 255)
                else:
                    rgba = bg
            rows.extend(rgba)
    ihdr = struct.pack(">2I5B", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


for dimension in (192, 512):
    (WEB / f"app-icon-{dimension}.png").write_bytes(render(dimension))
