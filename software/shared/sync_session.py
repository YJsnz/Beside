"""Copy the shared session adapter into independently buildable Harmony projects."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "software/shared/src/main/ets/session/SessionStore.ets"
TARGETS = [ROOT / f"software/{role}/entry/src/main/ets/services/SessionStore.ets"
           for role in ("parent", "teacher")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    source = SOURCE.read_bytes()
    for target in TARGETS:
        if args.check:
            if not target.exists() or target.read_bytes().replace(b"\r\n", b"\n") != source.replace(b"\r\n", b"\n"):
                raise SystemExit(f"会话适配器未同步：{target}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source)


if __name__ == "__main__":
    main()
