"""Record an independently consented idea linked to a live public ancestor."""

from ..questions.answers import _id
from .replay_materials import select_replay_materials
from .share_intake import record_share_intent, ShareConflict, ShareDenied


def record_memory_addition(conn, principal, *, parent_publication_id, **fields):
    _id(parent_publication_id)
    if fields.get("kind") not in ("idea", "suggestion"):
        raise ValueError("invalid addition kind")
    with conn.transaction(), conn.cursor() as cur:
        candidates = select_replay_materials(conn, principal, profile_id=fields["profile_id"],
            pack_id=fields["pack_id"], segment_id=fields["segment_id"], assignment_id=fields["assignment_id"],
            grant_id=fields["grant_id"], publication_id=parent_publication_id)
        if not candidates:
            raise ShareDenied("parent unavailable")
        # A private-family book must never become an ancestor of a class-wide chain.
        cur.execute("""SELECT p.id FROM community_material_publications p JOIN community_share_intents i ON i.id=p.intent_id
            JOIN story_pack_publications s ON s.pack_id=i.pack_id AND s.visibility='public'
            WHERE p.id=%s AND p.revoked_at IS NULL FOR SHARE OF p,i,s""", (parent_publication_id,))
        if not cur.fetchone():
            raise ShareDenied("parent unavailable")
        intent, created = record_share_intent(conn, principal, **fields)
        if created:
            cur.execute("INSERT INTO community_memory_links(child_intent_id,parent_publication_id) VALUES (%s,%s)",
                        (intent, parent_publication_id))
        else:
            cur.execute("SELECT parent_publication_id FROM community_memory_links WHERE child_intent_id=%s", (intent,))
            link = cur.fetchone()
            if not link or link[0] != parent_publication_id:
                raise ShareConflict("share event conflict")
        return intent, created
