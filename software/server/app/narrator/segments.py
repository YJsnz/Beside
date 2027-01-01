"""Internal local-render gate for approved, exact-book narration segments.

There is deliberately no HTTP text, audio, model export or provider endpoint.
"""

from dataclasses import dataclass
import json

from ..catalog.manifest_access import read_published_manifest
from ..dashboard.service import DashboardUnauthorized
from ..devices.credentials import authenticate_device
from ..questions.answers import _id
from .consents import authorized_pack


@dataclass(frozen=True)
class AuthorizedSegment:
    child_id: str
    pack_id: str
    segment_id: str
    consent_id: str
    text: str


def local_segment(conn, device_token, *, profile_id, pack_id, segment_id, consent_id, operation,
                  assignment_id=None, delivery_id=None):
    """Return only a published segment to trusted local rendering code.

    No free text or destination is accepted. The caller must recheck before each
    render and discard results on revocation. This is not an export interface.
    """
    if operation != "render_local":
        raise PermissionError("narration operation unavailable")
    for value in (profile_id, pack_id, segment_id, consent_id):
        _id(value)
    with conn.transaction(), conn.cursor() as cur:
        principal = authenticate_device(conn, device_token)
        if principal is None:
            raise DashboardUnauthorized()
        raw = read_published_manifest(conn, principal, profile_id=profile_id, pack_id=pack_id,
                                      assignment_id=assignment_id, delivery_id=delivery_id)
        # The manifest operation has locked and validated the active profile.
        cur.execute("SELECT child_id FROM device_profiles WHERE id=%s", (profile_id,))
        child = cur.fetchone()[0]
        authorized_pack(cur, child, consent_id, pack_id)
        manifest = json.loads(raw)
        for segment in manifest["segments"]:
            if segment["segmentId"] == segment_id and isinstance(segment.get("text"), str) and segment["text"].strip():
                return AuthorizedSegment(child, pack_id, segment_id, consent_id, segment["text"])
        raise PermissionError("approved segment unavailable")
