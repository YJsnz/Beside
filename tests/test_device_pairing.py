"""Pairing input and private credential storage, without physical hardware."""
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from device.reader.pairing import PairingClient, load_credential, save_credential, wait_for_key


class DevicePairingTests(unittest.TestCase):
    def test_claim_without_local_confirmation_never_sends_confirm(self):
        client = PairingClient.__new__(PairingClient)
        with patch.object(client, "_post") as post:
            self.assertFalse(client.confirm({"challenge_id": "challenge", "confirmation_token": "private"},
                                            lambda: False, "unused"))
            post.assert_not_called()

    def test_private_credential_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "private" / "credential.json"
            save_credential(path, "binding-1", "test-token")
            self.assertEqual(load_credential(path), {"binding_id": "binding-1", "device_token": "test-token"})
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o077, 0)
                path.chmod(0o644)
                with self.assertRaises(ValueError):
                    load_credential(path)

    def test_only_fresh_configured_key_press_confirms(self):
        event = struct.Struct("llHHi")
        samples = [event.pack(0, 0, 1, 42, 0), event.pack(0, 0, 1, 43, 1),
                   event.pack(0, 0, 1, 42, 2), event.pack(0, 0, 1, 42, 1)]
        with patch("builtins.open", unittest.mock.mock_open()) as opened, \
             patch("device.reader.pairing.select.select", return_value=([1], [], [])):
            opened.return_value.__enter__.return_value.read.side_effect = samples
            self.assertTrue(wait_for_key("test-input", 42, 5))
            self.assertEqual(opened.return_value.__enter__.return_value.read.call_count, 4)

    def test_timeout_does_not_confirm(self):
        with patch("builtins.open", unittest.mock.mock_open()), \
             patch("device.reader.pairing.select.select", return_value=([], [], [])):
            self.assertFalse(wait_for_key("test-input", 42, 1))


if __name__ == "__main__":
    unittest.main()
