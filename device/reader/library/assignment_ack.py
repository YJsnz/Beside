"""Acknowledge an installed class assignment for this device profile."""
from urllib.parse import quote, urlunsplit

from .delivery_ack import DeliveryAckClient


class AssignmentAckClient(DeliveryAckClient):
    def _build_ack_url(self, assignment_id):
        path = self._base_path + "/v1/assignment-deliveries/" + quote(assignment_id, safe="") + "/ack"
        return urlunsplit(("https", self._base_netloc, path, "", ""))
