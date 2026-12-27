import unittest
from unittest.mock import Mock

from device.reader.session.sharing_consent import ShareRequest, SharingConsent


class SharingTests(unittest.TestCase):
    def setUp(self):
        self.identity = ["child", "session"]
        self.granted = True
        self.gate = SharingConsent(lambda: tuple(self.identity), lambda request: self.granted)
        self.request = ShareRequest("child", "session", "action", "idea")
        self.send = Mock()

    def test_child_decline_overrides_guardian_and_cannot_be_reused(self):
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.gate.decide(self.request, accepted=False)
        self.gate.decide(self.request, accepted=True)
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.send.assert_not_called()

    def test_rechecks_permission_identity_simulation_and_single_use(self):
        self.gate.decide(self.request, accepted=True)
        self.granted = False
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.granted = True
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.request = ShareRequest("child", "session", "action-2", "idea")
        self.gate.decide(self.request, accepted=True)
        self.identity[0] = "other"
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.identity[0] = "child"
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.request = ShareRequest("child", "session", "action-3", "idea")
        self.gate.decide(self.request, accepted=True)
        self.assertTrue(self.gate.dispatch(self.request, self.send))
        self.assertFalse(self.gate.dispatch(self.request, self.send))
        self.send.assert_called_once()
        simulated = ShareRequest("child", "session", "sim", "idea")
        self.gate.decide(simulated, accepted=True, simulated=True)
        self.assertFalse(self.gate.dispatch(simulated, self.send))

    def test_failed_dispatch_cannot_send_again_without_new_consent(self):
        self.gate.decide(self.request, accepted=True)
        self.send.side_effect = OSError("uncertain delivery")
        with self.assertRaises(OSError):
            self.gate.dispatch(self.request, self.send)
        self.assertFalse(self.gate.dispatch(self.request, self.send))
