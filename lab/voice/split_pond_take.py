"""Split two locally generated Pond takes at reviewed silence boundaries.

This prepares private test resources only. It cannot verify words, voice or rights.
"""

import argparse
from pathlib import Path
import wave


STORY_BOUNDS_MS = (0, 5000, 10750, 16000)
ANSWER_BOUNDS_MS = (0, 3800, 7800, 12000)


def split_take(source, bounds, names):
    if (not names or len(bounds) != len(names) + 1 or bounds[0] != 0
            or any(type(v) is not int for v in bounds)
            or any(a >= b for a, b in zip(bounds, bounds[1:]))):
        raise ValueError("invalid cut boundaries")
    with wave.open(str(source), "rb") as wav:
        channels, width, rate, frames, compression, _ = wav.getparams()
        if compression != "NONE" or width != 2 or channels not in (1, 2):
            raise ValueError("expected mono or stereo PCM16")
        positions = [round(ms * rate / 1000) for ms in bounds]
        if positions[-1] > frames or frames - positions[-1] > rate // 10:
            raise ValueError("take duration does not match the cut plan")
        pieces = []
        for a, b in zip(positions, positions[1:]):
            wav.setpos(a)
            pieces.append(wav.readframes(b - a))
    return (channels, width, rate), list(zip(names, pieces))


def prepare(story, answers, output):
    story_format, body = split_take(story, STORY_BOUNDS_MS,
                                    [f"audio/seg-{i:03}.wav" for i in range(1, 4)])
    _, replies = split_take(answers, ANSWER_BOUNDS_MS,
                            [f"answers/answer-{i:03}.wav" for i in range(1, 4)])
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    for name, data in body + replies:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        fmt = story_format
        if name.startswith("answers/"):
            with wave.open(str(answers), "rb") as wav:
                fmt = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
        with wave.open(str(path), "wb") as wav:
            wav.setparams((*fmt, 0, "NONE", "not compressed"))
            wav.writeframes(data)
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--story-take", required=True, type=Path)
    parser.add_argument("--answer-take", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    prepare(args.story_take, args.answer_take, args.output)


if __name__ == "__main__":
    main()
