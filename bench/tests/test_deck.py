import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from infra import prepare_deck


class DeckCacheTests(unittest.TestCase):
    def test_offline_restart_restores_only_selected_assets_and_keeps_source_live(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as package:
            for name in ("dist/reveal.js", "unused.js"):
                entry = tarfile.TarInfo(f"package/{name}")
                entry.size = 4
                package.addfile(entry, io.BytesIO(b"test"))
        pin = ("reveal.js", "test", hashlib.sha256(data.getvalue()).hexdigest())
        data.seek(0)
        with tempfile.TemporaryDirectory() as tmp, patch.object(prepare_deck, "REVEAL", pin), \
                patch.object(prepare_deck, "RUNTIME", ("dist/reveal.js",)), \
                patch.object(prepare_deck, "NOTICES", ()), patch.object(prepare_deck, "urlopen", return_value=data) as fetch:
            root = Path(tmp)
            (root / "deck").mkdir()
            output = root / "build/deck"
            prepare_deck.prepare(root)
            runtime = output / "vendor/reveal/dist/reveal.js"
            runtime.unlink()
            prepare_deck.prepare(root)
            fetch.assert_called_once()
            self.assertEqual(runtime.read_bytes(), b"test")
            self.assertFalse((output / "vendor/reveal/unused.js").exists())
            (root / "deck/slides.md").write_text("# New title")
            self.assertEqual((output / "slides.md").read_text(), "# New title")

    def test_rejects_bad_download_and_damaged_cache_before_unpacking(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(prepare_deck, "urlopen", return_value=io.BytesIO(b"bad")):
            cache = Path(tmp)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                prepare_deck.archive(cache, *prepare_deck.REVEAL)
            self.assertFalse(list(cache.iterdir()))
            name, version, _ = prepare_deck.REVEAL
            (cache / f"{name}-{version}.tgz").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                prepare_deck.archive(cache, *prepare_deck.REVEAL)
