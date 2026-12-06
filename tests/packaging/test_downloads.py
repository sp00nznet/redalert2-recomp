from __future__ import annotations

import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docker.provision import download


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.network = patch(
            "socket.socket", side_effect=AssertionError("unit test networking blocked")
        )
        self.network.start()
        self.addCleanup(self.network.stop)

    def test_exact_content_is_retained(self) -> None:
        data = b"owned synthetic source archive"
        record = {
            "url": "https://example.invalid/source.tar",
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        with tempfile.TemporaryDirectory() as temporary:
            with patch("urllib.request.urlopen", return_value=io.BytesIO(data)):
                path = download(record, Path(temporary))
            self.assertEqual(path.read_bytes(), data)

    def test_changed_source_fails_without_fallback(self) -> None:
        record = {"url": "https://example.invalid/source.tar", "sha256": "0" * 64}
        with tempfile.TemporaryDirectory() as temporary:
            with patch(
                "urllib.request.urlopen", return_value=io.BytesIO(b"changed source")
            ) as request:
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    download(record, Path(temporary))
            self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
