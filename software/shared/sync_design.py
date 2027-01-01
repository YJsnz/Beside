"""Synchronize shared visual source into independently buildable Harmony apps."""

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "software/shared/src/main/ets/design"
FILES = ("Design.ets", "CharacterFrame.ets")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for role in ("parent", "teacher"):
        target_dir = ROOT / f"software/{role}/entry/src/main/ets/features/design"
        for name in FILES:
            source, target = SOURCE / name, target_dir / name
            data = source.read_bytes()
            if args.check:
                if not target.exists() or target.read_bytes().replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
                    raise SystemExit(f"视觉资源未同步：{target}")
            else:
                target_dir.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)


if __name__ == "__main__":
    main()
