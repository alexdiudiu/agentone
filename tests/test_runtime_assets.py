import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from provider import runtime_assets as assets
from provider.db import Conflict


class RuntimeAssets(unittest.TestCase):
    def test_current_and_known_legacy_bundle(self):
        self.assertEqual(assets.select(),assets.current())
        folder=next(assets.ROOT.iterdir())
        raw={n:(folder/n).read_bytes() for n in assets.FILES}
        self.assertEqual(assets.select(assets.fingerprint(raw)),raw)

    def test_unavailable_drift_and_symlink_fail_closed(self):
        raw={n:b'old fixture '+n.encode() for n in assets.FILES};hashes=assets.fingerprint(raw)
        with tempfile.TemporaryDirectory() as tmp,patch.object(assets,'ROOT',Path(tmp)):
            with self.assertRaises(Conflict):assets.select(hashes)
            folder=Path(tmp)/assets.bundle_id(hashes);folder.mkdir()
            for n,b in raw.items():(folder/n).write_bytes(b)
            self.assertEqual(assets.select(hashes),raw)
            path=folder/assets.FILES[0];path.write_bytes(b'tampered')
            with self.assertRaises(Conflict):assets.select(hashes)
            path.unlink();target=Path(tmp)/'outside';target.write_bytes(raw[assets.FILES[0]]);path.symlink_to(target)
            with self.assertRaises(Conflict):assets.select(hashes)
            with self.assertRaises(Conflict):assets.select({})
