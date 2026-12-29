"""Upload pending questions only under their original current local grant."""


def sync_authorized_questions(store, access, client, *, limit=100):
    if type(limit) is not int or not 0 <= limit <= 100:
        raise ValueError("invalid question upload limit")
    through, _ = store.pending_watermark()
    after = sent = acknowledged = 0

    def authorized_context(event_id):
        context = store.get_upload_context(event_id)
        if not context or not context.get("local_grant_id"):
            return None
        grant = access.access_for_grant(context["child_id"], context["book_id"], context["local_grant_id"])
        if grant is None:
            return None
        b = grant.binding
        if ((b.edition_id, b.profile_id, b.pack_id, b.assignment_id, b.family_delivery_id) !=
                (context["edition_id"], context["profile_id"], context["pack_id"],
                 context.get("assignment_id"), context.get("family_delivery_id"))):
            return None
        # A later grant must never deliver a question captured under an older grant.
        context = dict(context)
        if context.get("teacher_grant_id") != grant.teacher_grant_id:
            context.pop("teacher_grant_id", None)
        return context

    class OneQuestion:
        def __init__(self, item):
            self.item = item

        def list_pending(self, child, book, edition, segment):
            q = self.item
            return [q] if (q.child_id, q.book_id, q.edition_id, q.segment_id) == (
                child, book, edition, segment) else []

        def confirm(self, event_id):
            return store.confirm(event_id)

    while after < through and sent < limit:
        page = store.pending_page(after, through)
        if not page:
            break
        for after, item in page:
            if sent >= limit:
                break
            if authorized_context(item.event_id) is None:
                continue
            result = client.sync_once(item.child_id, item.book_id, item.edition_id, item.segment_id,
                store=OneQuestion(item), context_resolver=authorized_context)
            acknowledged += len(result.confirmed)
            sent += 1
    _, preserved = store.pending_watermark()
    return acknowledged, preserved
