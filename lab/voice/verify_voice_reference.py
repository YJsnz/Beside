"""Verify a recovered source WAV against the edited project voice reference.

This checks the unedited prefix's stereo downmix. It does not establish rights
or prove that a synthesis model can reproduce the voice. Never pass a .dat file.
"""
import argparse
from array import array
import json
from pathlib import Path
import sys
import wave

REFERENCE = Path(__file__).with_name("reference") / "approved-storyteller.wav"
PREFIX_FRAMES = 326400


def verify(source, reference=REFERENCE, *, frames=PREFIX_FRAMES, tolerance=2):
    if type(frames) is not int or frames < 1 or type(tolerance) is not int or tolerance < 0:
        raise ValueError("invalid comparison limits")
    with wave.open(str(source), "rb") as a, wave.open(str(reference), "rb") as b:
        for wav in (a, b):
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (48000, 2, 2, "NONE"):
                raise ValueError("expected 48 kHz stereo PCM16")
            if wav.getnframes() < frames:
                raise ValueError("WAV is shorter than the comparison prefix")
        maximum = 0
        remaining = frames
        while remaining:
            count = min(8192, remaining)
            samples = []
            for wav in (a, b):
                raw = wav.readframes(count)
                if len(raw) != count * 4:
                    raise ValueError("truncated WAV")
                values = array("h", raw)
                if sys.byteorder != "little":
                    values.byteswap()
                samples.append(values)
            x, y = samples
            maximum = max(maximum, max(abs(x[i] + x[i+1] - y[i] - y[i+1])
                                       for i in range(0, len(x), 2)))
            if maximum > tolerance:
                raise ValueError("source does not match the reference prefix")
            remaining -= count
    return {"frames": frames, "maximum_channel_sum_difference": maximum}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_wav", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.source_wav)))
    except (ValueError, OSError, wave.Error, EOFError) as error:
        parser.error(str(error))
