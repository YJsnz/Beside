"""Assemble reviewed recordings for the current offline reading session."""

from .prepared_answer_player import PreparedAnswerError, PreparedAnswerPlayer
from .prepared_pack import load_prepared_answers
from .tts_answer_player import current_answer_guard
from ..adapters.alsa_output import AlsaPcmOutput


# Project voice selection. This identifier does not provide a synthesis model.
DEFAULT_PREPARED_VOICE_ID = "approved-storyteller-reference-v1"


def make_prepared_answer_player(reader, *, voice_id=DEFAULT_PREPARED_VOICE_ID,
                                device="plughw:CARD=Device,DEV=0", output_factory=AlsaPcmOutput):
    """Create a session-bound player for an already authorized reading pack.

    The caller authorizes the current pack for the child before calling.
    Missing or mismatched recordings fail closed and never select another voice.
    """
    guard = current_answer_guard(reader)
    pack = reader.installed_pack
    if pack.manifest.get("narrationId") != voice_id:
        raise PreparedAnswerError("narration voice does not match selected voice")
    records = load_prepared_answers(pack, voice_id=voice_id)
    return PreparedAnswerPlayer(pack.root, records, voice_id=voice_id, is_current=guard,
                                device=device, output_factory=output_factory)
