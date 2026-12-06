from __future__ import annotations

import hashlib
import struct
import unittest
from typing import Any
from unittest.mock import patch

from tools.packaging.signatures import verify_code_pages


def code_directory(image: bytes) -> Any:
    name = b"owned-fixture\0"
    page_size = 4096
    digests = b"".join(
        hashlib.sha256(image[i : i + page_size]).digest() for i in range(0, len(image), page_size)
    )
    offset = 44 + len(name)
    return (
        struct.pack(
            ">9I4BI",
            0xFADE0C02,
            offset + len(digests),
            0x20001,
            2,
            offset,
            44,
            0,
            len(digests) // 32,
            len(image),
            32,
            2,
            0,
            12,
            0,
        )
        + name
        + digests
    )


class SignatureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.network = patch(
            "socket.socket", side_effect=AssertionError("unit test networking blocked")
        )
        self.network.start()
        self.addCleanup(self.network.stop)
        self.image = bytes(range(256)) * 17
        self.directory = code_directory(self.image)

    def test_complete_pages_and_partial_final_page(self) -> None:
        result = verify_code_pages(self.image, self.directory)
        self.assertEqual(result["code_pages"], 2)
        self.assertEqual(result["covered_bytes"], len(self.image))

    def test_changed_code_is_rejected(self) -> None:
        for position in (0, 4095, 4096, len(self.image) - 1):
            with self.subTest(position=position):
                changed = bytearray(self.image)
                changed[position] ^= 1
                with self.assertRaisesRegex(ValueError, "hash mismatch"):
                    verify_code_pages(changed, self.directory)

    def test_truncated_or_unbounded_directory_is_rejected(self) -> None:
        for length in (0, 43, 44, len(self.directory) - 1):
            with self.subTest(length=length), self.assertRaises(ValueError):
                verify_code_pages(self.image, self.directory[:length])
        for offset, value in ((16, 0xFFFFFFFF), (20, 0xFFFFFFFF), (28, 1), (32, 0xFFFFFFFF)):
            changed = bytearray(self.directory)
            struct.pack_into(">I", changed, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                verify_code_pages(self.image, changed)

    def test_other_signing_schemes_are_explicitly_unsupported(self) -> None:
        for offset, value in ((15, 0), (36, 20), (37, 1), (39, 0)):
            changed = bytearray(self.directory)
            changed[offset] = value
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                verify_code_pages(self.image, changed)


if __name__ == "__main__":
    unittest.main()
