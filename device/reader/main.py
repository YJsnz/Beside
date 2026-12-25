"""Offline reader smoke test for trusted local StoryPack files."""
import argparse
import hashlib
import json
from pathlib import Path
import wave
from zipfile import BadZipFile, ZipFile


class SimulatedOutput:
    """Consume PCM without opening a physical audio device."""

    def play(self, source):
        frame_size = source.getnchannels() * source.getsampwidth()
        size = 0
        while block := source.readframes(2048):
            size += len(block)
        if not size or size != source.getnframes() * frame_size:
            raise ValueError("empty or incomplete PCM")
        return size // frame_size


def read_segment(pack, segment, output):
    with ZipFile(pack) as archive:
        story = json.loads(archive.read("story.json"))
        if not any(item["segmentId"] == segment for item in story["segments"]):
            raise ValueError("unknown segment")
        with archive.open(f"audio/{segment}.wav") as stream, wave.open(stream) as audio:
            return output.play(audio)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack", type=Path)
    parser.add_argument("--segment", required=True)
    parser.add_argument("--simulate", required=True, action="store_true")
    args = parser.parse_args()
    build = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    print(f"reader build={build} output=simulated")
    try:
        frames = read_segment(args.pack, args.segment, SimulatedOutput())
    except (OSError, KeyError, ValueError, BadZipFile, EOFError, wave.Error) as error:
        parser.error(str(error))
    print(f"segment={args.segment} frames={frames} completed")
