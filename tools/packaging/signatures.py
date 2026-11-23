"""Compare Mach-O code pages with their local SHA-256 signatures.

Native Apple signature policy needs separate tests on a Mac."""

from __future__ import annotations

import hashlib
import struct

from .types import (
    Record,
)


def verify_code_pages(image: bytes, directory: bytes) -> Record:
    if len(directory) < 44:
        raise ValueError("truncated CodeDirectory")
    (
        magic,
        length,
        _version,
        flags,
        offset,
        identifier,
        special_slots,
        slots,
        limit,
        size,
        algorithm,
        _platform,
        page_shift,
    ) = struct.unpack_from(">9I4B", directory)
    if magic != 0xFADE0C02 or length != len(directory):
        raise ValueError("invalid CodeDirectory envelope")
    if not flags & 2 or size != 32 or algorithm != 2:
        raise ValueError("expected ad-hoc SHA-256 CodeDirectory")
    if not 0 < page_shift <= 20 or not 0 < limit <= len(image):
        raise ValueError("unsupported code extent/page size")
    page_size = 1 << page_shift
    if slots != (limit + page_size - 1) // page_size:
        raise ValueError("incomplete code-page inventory")
    if offset - special_slots * size < 44 or offset + slots * size > length:
        raise ValueError("out-of-bounds digest inventory")
    if not 44 <= identifier < offset - special_slots * size:
        raise ValueError("invalid signature identifier")
    if b"\0" not in directory[identifier : offset - special_slots * size]:
        raise ValueError("unterminated signature identifier")
    for index in range(slots):
        page = image[index * page_size : min((index + 1) * page_size, limit)]
        expected = directory[offset + index * size : offset + (index + 1) * size]
        if hashlib.sha256(page).digest() != expected:
            raise ValueError(f"code-page hash mismatch at slot {index}")
    return {"code_pages": slots, "covered_bytes": limit, "hash": "sha256", "ad_hoc": True}
