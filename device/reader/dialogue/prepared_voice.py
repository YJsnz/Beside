"""Assemble reviewed recordings for the current offline reading session."""

from .prepared_answer_player import MissingPreparedAnswer, PreparedAnswerError, PreparedAnswerPlayer
from .narration_answer_player import NarrationAnswerPlayer
from .prepared_pack import INDEX_PATH, load_prepared_answers
from .tts_answer_player import TtsAnswerPlayer, current_answer_guard
from .answer_cue import make_answer_cue
from ..adapters.alsa_output import AlsaPcmOutput


# Project voice selection. This identifier does not provide a synthesis model.
DEFAULT_PREPARED_VOICE_ID = "approved-storyteller-reference-v1"


def make_prepared_answer_player(reader, *, voice_id=DEFAULT_PREPARED_VOICE_ID,
                                device="plughw:CARD=Device,DEV=0", output_factory=AlsaPcmOutput, before_output=None):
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
                                device=device, output_factory=output_factory, before_output=before_output)


def make_hybrid_answer_player(reader, *, tts=None, tts_voice_id=None, remote_voice=None,
                              voice_id=DEFAULT_PREPARED_VOICE_ID,
                              device="plughw:CARD=Device,DEV=0", output_factory=AlsaPcmOutput):
    """Prefer recordings; synthesize missing answers only with an explicitly matched voice.

    The host must provision and verify the authorized TTS voice. An identifier
    alone cannot prove that the synthesizer actually uses the selected voice.
    Invalid recordings and output failures never trigger a second playback.
    """
    if (tts is None) != (tts_voice_id is None) or (tts is not None and tts_voice_id != voice_id):
        raise PreparedAnswerError("configured synthesis voice does not match selected voice")
    guard = current_answer_guard(reader)
    cue = make_answer_cue(is_current=guard, device=device, output_factory=output_factory)
    pack = reader.installed_pack
    has_index = any(asset.get("path") == INDEX_PATH for asset in pack.manifest["assets"])
    if not has_index:
        if pack.manifest.get("narrationId") != voice_id:
            raise PreparedAnswerError("narration voice does not match selected voice")
        prepared = PreparedAnswerPlayer(pack.root, (), voice_id=voice_id, is_current=guard,
                                        device=device, output_factory=output_factory, before_output=cue)
    else:
        prepared = make_prepared_answer_player(reader, voice_id=voice_id, device=device,
                                               output_factory=output_factory, before_output=cue)
    narration = (NarrationAnswerPlayer(reader, voice_id=voice_id, is_current=guard,
                                      device=device, output_factory=output_factory, before_output=cue)
                 if hasattr(reader, "segment_wavs") else None)
    synthesized = (TtsAnswerPlayer(tts, is_current=guard, device=device,
                                   output_factory=output_factory, before_output=cue) if tts is not None else None)

    def play(flow):
        try:
            return prepared(flow)
        except MissingPreparedAnswer:
            if narration is not None:
                try:
                    return narration(flow)
                except MissingPreparedAnswer:
                    pass
            if remote_voice is not None and getattr(flow, "dynamic_voice", None) is not None:
                from .remote_voice import BoundRemoteTts
                remote = TtsAnswerPlayer(BoundRemoteTts(remote_voice, flow), is_current=guard, device=device,
                                         output_factory=output_factory, before_output=cue)
                return remote(flow)
            if synthesized is None:
                raise
            return synthesized(flow)

    return play
