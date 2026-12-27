"""Expose only currently authorized sessions to the reading upload client."""


class AuthorizedJournalView:
    """Keep revoked events locally while allowing other sessions to upload.

    The caller must refresh the replica before constructing this view and must
    not use it after a failed refresh. The server independently reauthorizes.
    """

    def __init__(self, journal, access):
        self.journal, self.access = journal, access

    def pending(self, limit=100):
        if type(limit) is not int or not 0 <= limit <= 100:
            raise ValueError("invalid batch limit")
        allowed = {(g.grant_id, g.binding.profile_id, g.binding.pack_id,
                    g.binding.assignment_id, g.binding.family_delivery_id)
                   for g in self.access.grants() if g.grant_id is not None}
        events, after = [], 0
        while len(events) < limit:
            rows = self.journal.pending_with_origins(after, 100)
            if not rows:
                break
            for cursor, event, origin, grant_id in rows:
                after = cursor
                key = (grant_id, event["profile_id"], origin.get("pack_id"),
                       origin.get("assignment_id"), origin.get("family_delivery_id"))
                if key in allowed:
                    events.append(event)
                    if len(events) == limit:
                        break
        return events

    def acknowledge(self, event_id):
        return self.journal.acknowledge(event_id)
