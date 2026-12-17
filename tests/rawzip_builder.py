"""ZIP archives whose member names are given as raw bytes, as Windows Explorer's "Compressed
(zipped) folder" writes them: in the system's DOS code page, without the UTF-8 flag.

:mod:`zipfile` always writes non-ASCII names as UTF-8 with the flag, so the tests of
:mod:`gnnote.batch`'s name decoding build their archives here (stored members, MS-DOS as
the creating system, fixed time stamps).
"""
from __future__ import annotations

import io
import struct
import zlib
from typing import Dict, Optional, Sequence, Tuple

__all__ = ["raw_zip", "unicode_path_extra"]


def unicode_path_extra(raw: bytes, name: str, crc: Optional[int] = None) -> bytes:
    """Info-ZIP's Unicode Path extra field (0x7075) giving ``name`` for the raw name ``raw``
    (``crc`` overrides the CRC-32 of ``raw`` it must carry)."""
    data = struct.pack("<BI", 1, zlib.crc32(raw) & 0xFFFFFFFF if crc is None else crc) + name.encode("utf-8")
    return struct.pack("<HH", 0x7075, len(data)) + data


def raw_zip(members: Sequence[Tuple[bytes, bytes]], flags: int = 0,
            extras: Optional[Dict[bytes, bytes]] = None, system: int = 0) -> bytes:
    """A stored ZIP of ``(raw name, data)`` members; a name ending in ``/`` is a folder entry.
    ``flags`` are the general purpose flags of every member (``0x800`` marks UTF-8 names),
    ``extras`` the extra field of a name, ``system`` the creating system (0: MS-DOS)."""
    out = io.BytesIO()
    central = []
    for name, data in members:
        crc = zlib.crc32(data) & 0xFFFFFFFF
        extra = (extras or {}).get(name, b"")
        offset = out.tell()
        out.write(struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, 0, 0, 0x21, crc, len(data), len(data),
                              len(name), len(extra)) + name + extra + data)
        attributes = 0x10 if name.endswith(b"/") else 0x20  # MS-DOS directory / archive bit
        central.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, (system << 8) | 20, 20, flags, 0, 0, 0x21, crc,
                                   len(data), len(data), len(name), len(extra), 0, 0, 0, attributes, offset)
                       + name + extra)
    directory = b"".join(central)
    start = out.tell()
    out.write(directory)
    out.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(members), len(members), len(directory), start, 0))
    return out.getvalue()
