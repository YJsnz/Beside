import unittest
from unittest.mock import Mock

from device.reader.session.idea_sharing import IdeaSharing
from device.reader.session.sharing_consent import ShareRequest, SharingConsent


class IdeaSharingTests(unittest.TestCase):
    def setUp(self):
        self.grant = True
        self.gate = SharingConsent(lambda: ("child", "session"), lambda request: self.grant)
        self.flow = IdeaSharing(self.gate)
        self.request = ShareRequest("child", "session", "idea-1", "idea")
        self.confirm, self.send = Mock(return_value=True), Mock()

    def offer(self, **kwargs):
        return self.flow.offer(self.request, "我喜欢纸船", confirm_child=self.confirm, send=self.send, **kwargs)

    def test_separate_confirmation_and_simulation_exclusion(self):
        self.assertFalse(self.offer(simulated=True))
        self.confirm.assert_not_called()
        self.assertTrue(self.offer())
        self.send.assert_called_once_with(self.request, "我喜欢纸船")
        self.assertFalse(self.offer())

    def test_decline_or_revocation_during_prompt_never_sends(self):
        self.confirm.return_value = False
        self.assertFalse(self.offer())
        self.send.assert_not_called()
        self.request = ShareRequest("child", "session", "idea-2", "idea")
        def revoke(request):
            self.grant = False
            return True
        self.confirm.side_effect = revoke
        self.assertFalse(self.offer())
        self.send.assert_not_called()
