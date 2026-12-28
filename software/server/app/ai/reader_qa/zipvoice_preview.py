"""Internal timing and WAV preview. Run with python -m ...zipvoice_preview."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import time
import wave

from . import zipvoice_engine


async def preview(voice_id, text, output):
    start = time.perf_counter()
    first = None
    size = 0
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Never overwrite an existing recording.
    with output.open("xb") as file:
        with wave.open(file, "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            async for block in zipvoice_engine.stream_pcm(voice_id, text):
                if first is None:
                    first = time.perf_counter() - start
                wav.writeframesraw(block)
                size += len(block)
    elapsed = time.perf_counter() - start
    duration = size / 48000
    return {"first_block_seconds": first, "elapsed_seconds": elapsed,
            "audio_seconds": duration, "rtf": elapsed / duration if duration else None,
            "output": str(output)}


def main():
    parser = argparse.ArgumentParser(description="内部 ZipVoice 计时试听")
    parser.add_argument("--text", default="纸船顺着河水慢慢漂走了。小朋友，你想知道它去了哪里吗？")
    parser.add_argument("--output", required=True, help="新建 WAV 文件路径，建议放在 private 下")
    args = parser.parse_args()
    voice_id = os.environ.get("BESIDE_TTS_VOICE_ID")
    if not zipvoice_engine.configured(voice_id):
        parser.error("ZipVoice 配置或参考音频校验失败")
    print(json.dumps(asyncio.run(preview(voice_id, args.text, args.output)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
