# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 The DIY-Port project
"""The per-instance diyport.env reader/writer."""
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import envfile  # noqa: E402


class TestEnvFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "diyport.env")

    def test_parse_last_wins_and_quotes(self):
        values, _ = envfile.parse('A="x"\nA=y\nB=1\n')
        self.assertEqual(values, {"A": "y", "B": "1"})

    def test_missing_file_is_empty(self):
        self.assertEqual(envfile.read(self.path), ({}, ""))

    def test_write_creates_updates_and_keeps_unknown(self):
        with open(self.path, "w") as f:
            f.write("# keep me\nOTHER=1\nAIPORT_FACE_THRESH=0.5\n")
        changed, backup = envfile.write(self.path, {"AIPORT_FACE_THRESH": "0.9"})
        self.assertEqual(changed, ["AIPORT_FACE_THRESH"])
        self.assertTrue(backup and os.path.exists(backup))
        with open(self.path) as f:
            text = f.read()
        self.assertIn("# keep me", text)
        self.assertIn("OTHER=1", text)
        self.assertIn("AIPORT_FACE_THRESH=0.9", text)
        self.assertEqual(text.count("AIPORT_FACE_THRESH="), 1)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_write_appends_once(self):
        envfile.write(self.path, {"AIPORT_FACE_THRESH": "0.9"})
        envfile.write(self.path, {"AIPORT_FACE_THRESH": "0.9"})
        with open(self.path) as f:
            text = f.read()
        self.assertEqual(text.count("AIPORT_FACE_THRESH="), 1)

    def test_clear_removes_the_line(self):
        envfile.write(self.path, {"AIPORT_FACE_THRESH": "0.9"})
        changed, _ = envfile.write(self.path, {"AIPORT_FACE_THRESH": None})
        self.assertEqual(changed, ["AIPORT_FACE_THRESH"])
        with open(self.path) as f:
            self.assertNotIn("AIPORT_FACE_THRESH", f.read())

    def test_invalid_key_and_value_raise(self):
        with self.assertRaises(envfile.EnvError):
            envfile.write(self.path, {"AIPORT_NOT_REAL": "1"})
        with self.assertRaises(envfile.EnvError):
            envfile.write(self.path, {"AIPORT_FACE_THRESH": "2"})
        self.assertFalse(os.path.exists(self.path))

    def test_backup_retention_keeps_five(self):
        with open(self.path, "w") as f:
            f.write("AIPORT_FACE_THRESH=0.5\n")
        for day in range(1, 8):
            open(f"{self.path}.bak-2026010{day}", "w").close()
        envfile._backup(self.path)
        backups = [n for n in os.listdir(self.tmp.name)
                   if n.startswith("diyport.env.bak-")]
        self.assertEqual(len(backups), 5)

    def test_public_values_file_wins_and_env_fills(self):
        envfile.write(self.path, {"AIPORT_FACE_THRESH": "0.9"})
        values, error = envfile.public_values(self.path, {"AIPORT_LPR_THRESH": "0.7"})
        self.assertEqual(error, "")
        self.assertEqual(values["AIPORT_FACE_THRESH"]["value"], "0.9")
        self.assertTrue(values["AIPORT_FACE_THRESH"]["from_file"])
        self.assertEqual(values["AIPORT_LPR_THRESH"]["value"], "0.7")
        self.assertTrue(values["AIPORT_LPR_THRESH"]["from_env"])

    def test_write_identity_keeps_other_keys(self):
        with open(self.path, "w") as f:
            f.write("# keep me\nOTHER=1\nAIPORT_PLATFORM=old\n")
        changed, backup = envfile.write_identity(self.path, {
            "AIPORT_SYSID": "0xa5f5",
            "AIPORT_PLATFORM": "UP AI PORT X",
        })
        self.assertEqual(sorted(changed), ["AIPORT_PLATFORM", "AIPORT_SYSID"])
        self.assertTrue(backup and os.path.exists(backup))
        with open(self.path) as f:
            text = f.read()
        self.assertIn("OTHER=1", text)
        self.assertIn("AIPORT_SYSID=0xa5f5", text)
        self.assertIn("AIPORT_PLATFORM=UP AI PORT X", text)

    def test_write_identity_rejects_unknown_keys(self):
        with self.assertRaises(envfile.EnvError):
            envfile.write_identity(self.path, {"AIPORT_NAME": "nope"})


if __name__ == "__main__":
    unittest.main()
