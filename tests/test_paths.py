import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class PathsTests(unittest.TestCase):
    def test_app_candidates_honor_override(self):
        from offload.paths import app_candidates

        with patch.dict(os.environ, {"OFFLOAD_APP": "/tmp/Custom Bot.app"}, clear=False):
            paths = app_candidates()
        self.assertEqual(paths, [Path("/tmp/Custom Bot.app")])

    def test_find_app_none_when_missing(self):
        from offload.paths import find_app

        with patch.dict(os.environ, {"OFFLOAD_APP": "/tmp/does-not-exist-offload.app"}, clear=False):
            self.assertIsNone(find_app())

    def test_find_app_with_plist(self):
        from offload.paths import find_app

        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Grok Bot.app"
            plist = app / "Contents" / "Info.plist"
            plist.parent.mkdir(parents=True)
            plist.write_text("stub", encoding="utf-8")
            with patch.dict(os.environ, {"OFFLOAD_APP": str(app)}, clear=False):
                self.assertEqual(find_app(), app)


class ProfileTests(unittest.TestCase):
    def test_loads_bundled_0_77(self):
        from offload.profile import load_profile

        data = load_profile("0.77.0")
        self.assertEqual(data["app_version"], "0.77.0")
        self.assertEqual(data["seal"]["keychain"], "Grok Bot Safe Storage")
        self.assertIn("CreateGrokBotTemporalAgent", data["methods"])

    def test_loads_bundled_1_0_1(self):
        from offload.profile import load_profile

        data = load_profile("1.0.1")
        self.assertEqual(data["app_version"], "1.0.1")
        self.assertEqual(data["compatible_with"], "0.77.0")

    def test_loads_bundled_1_7_0_and_same_major_fallback(self):
        from offload.profile import load_profile

        data = load_profile("1.7.0")
        self.assertEqual(data["app_version"], "1.7.0")

        fb = load_profile("1.9.3")
        self.assertEqual(fb["app_version"], "1.7.0")
        self.assertEqual(fb["_fallback_for"], "1.9.3")

    def test_unknown_version_lists_known(self):
        from offload.profile import ProfileError, load_profile

        with self.assertRaises(ProfileError) as ctx:
            load_profile("0.0.0-not-a-real-version")
        self.assertIn("0.77.0", str(ctx.exception))

    def test_offload_profile_file_override(self):
        from offload.profile import load_profile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sand-9.9.9.json"
            path.write_text(
                json.dumps({"app_version": "9.9.9", "base": "https://example.invalid", "seal": {}}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"OFFLOAD_PROFILE": str(path)}, clear=False):
                data = load_profile("ignored")
            self.assertEqual(data["app_version"], "9.9.9")
