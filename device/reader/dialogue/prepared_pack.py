"""Load the optional prepared-answer index from an installed StoryPack."""

import hashlib
import json
from pathlib import Path, PurePosixPath

from .prepared_answer_player import PreparedAnswer, PreparedAnswerError

INDEX_PATH = "prepared-answers.json"
MAX_INDEX_BYTES = 256 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PreparedAnswerError("duplicate index field")
        result[key] = value
    return result


def _safe_asset(value):
    return (isinstance(value, str) and bool(value) and "\\" not in value and ":" not in value
            and all(part not in ("", ".", "..") for part in value.split("/"))
            and not PurePosixPath(value).is_absolute())


def load_prepared_answers(pack, *, voice_id):
    """Read an installed pack's index. Caller must authorize the pack for this session.

    Audio bytes are verified by PreparedAnswerPlayer immediately before playback.
    The review reference is metadata, and does not itself grant permission.
    """
    if not isinstance(voice_id, str) or not voice_id.strip():
        raise ValueError("voice_id is required")
    manifest = pack.manifest
    try:
        assets = {item["path"]: item for item in manifest["assets"]}
        segments = {item["segmentId"] for item in manifest["segments"]}
        index_asset = assets[INDEX_PATH]
        if not 0 < index_asset["size"] <= MAX_INDEX_BYTES:
            raise PreparedAnswerError("invalid index size")
        root = Path(pack.root).resolve()
        path = (root / INDEX_PATH).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size != index_asset["size"]:
            raise PreparedAnswerError("invalid index path or size")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != index_asset["sha256"]:
            raise PreparedAnswerError("index digest mismatch")
        index = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=lambda _: _reject_constant())
        if (not isinstance(index, dict) or set(index) !=
                {"version", "bookId", "editionId", "packRevision", "voiceId", "entries"}
                or type(index["version"]) is not int or index["version"] != 1
                or type(index["packRevision"]) is not int
                or (index["bookId"], index["editionId"], index["packRevision"], index["voiceId"]) !=
                   (pack.book_id, pack.edition_id, pack.pack_revision, voice_id)
                or not isinstance(index["entries"], list) or not 1 <= len(index["entries"]) <= 1000):
            raise PreparedAnswerError("index identity or format mismatch")
        records = []
        keys = set()
        for entry in index["entries"]:
            if (not isinstance(entry, dict) or set(entry) != {"segmentId", "text", "asset", "reviewReference"}
                    or not all(isinstance(value, str) and value.strip() for value in entry.values())
                    or entry["segmentId"] not in segments or not _safe_asset(entry["asset"])
                    or not entry["asset"].lower().endswith(".wav") or entry["asset"] not in assets):
                raise PreparedAnswerError("invalid prepared answer entry")
            record = PreparedAnswer(pack.book_id, pack.edition_id, pack.pack_revision, entry["segmentId"],
                                    entry["text"], voice_id, entry["asset"], assets[entry["asset"]]["sha256"])
            if record.key in keys:
                raise PreparedAnswerError("duplicate prepared answer")
            keys.add(record.key)
            records.append(record)
        return tuple(records)
    except (KeyError, TypeError, ValueError, OSError, UnicodeError) as error:
        raise PreparedAnswerError("could not load prepared answer index") from error


def _reject_constant():
    raise PreparedAnswerError("invalid JSON constant")
