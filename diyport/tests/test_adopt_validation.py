# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adopt POST is unauthenticated: malformed values must never be saved or
crash a reader of the saved state."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config  # noqa: E402
import http_api  # noqa: E402

BAD = (
    {"hosts": 5}, {"hosts": {"a": 1}}, {"hosts": "console:7442"}, {"hosts": [5]},
    {"hosts": [""]}, {"hosts": 0, "token": "t"}, {"token": {"a": 1}},
    {"hosts": ["console:7442"], "token": 5}, {"hosts": []}, {}, [], None,
)


class TestAdoptValidation(unittest.TestCase):
    def test_malformed_payloads_are_not_saved(self):
        handler = object.__new__(http_api.Handler)
        handler.server = mock.Mock(aiport_config={})
        with mock.patch.object(http_api.config, "atomic_write_json") as write:
            for payload in BAD:
                self.assertFalse(handler._persist_adopt(payload), payload)
        write.assert_not_called()

    def test_normal_payloads_are_accepted(self):
        for payload in ({"hosts": ["console:7442"], "token": "t", "protocol": "wss"},
                        {"hosts": ["console:7442"]}, {"token": "t"}):
            self.assertTrue(config.valid_adopt_payload(payload), payload)

    def test_a_bad_saved_state_reads_as_not_adopted(self):
        with tempfile.TemporaryDirectory() as d:
            for state in ({"hosts": 5}, {"hosts": {"a": 1}, "token": {}}, [1]):
                with open(os.path.join(d, "adopt_state.json"), "w") as f:
                    json.dump(state, f)
                self.assertFalse(config.is_adopted(d), state)
                self.assertEqual(config.console_host(d), "", state)


if __name__ == "__main__":
    unittest.main()
