"""Private owner-supplied sample. No read or export endpoint is exposed."""

import hashlib
import io
import wave

from ..ai.parent_assistant.sessions import _guardian
from ..family_interaction.practice_media import _wav, RATE
from .consents import _get, authorized_pack


def save_sample(conn, token, child, cid, raw):
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child)
        row, packs = _get(cur, child, cid)
        if (row[0], row[1]) != (family, member) or row[3] is None or row[4] is not None:
            raise PermissionError("owner consent required")
        for pack in packs:
            authorized_pack(cur, child, cid, pack)
        audio = _wav(raw, 10)
        with wave.open(io.BytesIO(audio), "rb") as wav:
            if wav.getnframes() < RATE * 3:
                raise ValueError("sample too short")
        digest = hashlib.sha256(audio).hexdigest()
        cur.execute("SELECT audio_sha256 FROM narrator_samples WHERE consent_id=%s", (cid,))
        old = cur.fetchone()
        if old:
            if old[0] != digest:
                raise RuntimeError("revision conflict")
            return {"stored": True}
        cur.execute("INSERT INTO narrator_samples(consent_id,audio,audio_sha256) VALUES (%s,%s,%s)", (cid, audio, digest))
        return {"stored": True}
