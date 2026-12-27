from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from device.reader.session.rest_advisory import RestAdvisory


class RestAdvisoryTests(unittest.TestCase):
    def test_limit_permission_persistence_and_no_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rest.db"
            advisory = RestAdvisory(path)
            day = date(2026, 12, 21)
            resolve, play = Mock(return_value=None), Mock(return_value=True)
            options = dict(resolve_authorized_audio=resolve, play=play)
            self.assertEqual(advisory.check("child", day, 99, 100, **options), "below_limit")
            resolve.assert_not_called()
            self.assertEqual(advisory.check("child", day, 100, 100, **options), "no_authorized_audio")
            play.assert_not_called()
            resolve.return_value = "verified-local-prompt"
            self.assertEqual(advisory.check("child", day, 100, 100, **options), "played")
            advisory.close()
            advisory = RestAdvisory(path)
            try:
                self.assertEqual(advisory.check("child", day, 200, 100, **options), "already_offered")
                self.assertEqual(advisory.check("child", date(2026, 12, 22), 100, 100, **options), "played")
                self.assertEqual(play.call_count, 2)
            finally:
                advisory.close()

    def test_failed_audio_does_not_lock_or_repeat(self):
        advisory = RestAdvisory(":memory:")
        try:
            play = Mock(side_effect=OSError())
            args = ("child", date(2026, 12, 21), 100, 100)
            opts = dict(resolve_authorized_audio=lambda c: "approved", play=play)
            self.assertEqual(advisory.check(*args, **opts), "interrupted")
            self.assertEqual(advisory.check(*args, **opts), "already_offered")
            play.assert_called_once()
        finally:
            advisory.close()
