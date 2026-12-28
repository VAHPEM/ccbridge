"""Writes icon.png and icon.ico beside this file from `ccbridge/icons/`: Tauri's build wants both."""
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
PNGS = HERE.parent.parent / "ccbridge" / "icons"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def ico(pngs):
    """{size: PNG bytes} -> the .ico file."""
    at, rows, body = 6 + 16 * len(pngs), b"", b""
    for size, png in pngs.items():
        rows += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), at + len(body))
        body += png
    return struct.pack("<HHH", 0, 1, len(pngs)) + rows + body


if __name__ == "__main__":
    (HERE / "icon.png").write_bytes((PNGS / "256.png").read_bytes())
    (HERE / "icon.ico").write_bytes(ico({n: (PNGS / f"{n}.png").read_bytes() for n in SIZES}))
