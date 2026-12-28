"""Play a short, softly enveloped cue before a spoken answer."""

import math
import struct

from ..adapters.alsa_output import AlsaPcmOutput
from .question_flow import QuestionFlowStateError


def answer_cue_pcm():
    rate, frames, fade = 16000, 2880, 240
    tone = bytearray()
    for i in range(frames):
        envelope = min(1.0, i / fade, (frames - 1 - i) / fade)
        tone.extend(struct.pack("<h", round(1500 * envelope * math.sin(2 * math.pi * 660 * i / rate))))
    return bytes(tone) + bytes(1600 * 2)


def make_answer_cue(*, is_current, device="plughw:CARD=Device,DEV=0", output_factory=AlsaPcmOutput):
    """Return a cue callback to invoke only after valid answer PCM is available."""
    if not callable(is_current):
        raise TypeError("current-session guard required")

    def cue(flow):
        def check():
            if not is_current(flow):
                raise QuestionFlowStateError("reading context changed before answer cue completed")

        check()
        output = output_factory(sample_rate=16000, channels=1, device=device)
        try:
            output.write(answer_cue_pcm())
            output.close()
        except BaseException:
            output.abort()
            raise
        check()

    return cue


def with_answer_cue(player, **kwargs):
    """Wrap a player that already guarantees answer audio is available."""
    if not callable(player):
        raise TypeError("player required")
    cue = make_answer_cue(**kwargs)

    def play(flow):
        cue(flow)
        return player(flow)

    return play
