"""Tests for the P03-02 original three-page StoryPack sample compiler."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import shutil
import sys
import unittest
import uuid
import wave
import zipfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
COMPILER_DIR = REPO_ROOT / "content" / "storypack" / "compiler"
COMPILER_PATH = COMPILER_DIR / "build_sample.py"
SAMPLE_SCRIPT_PATH = COMPILER_DIR / "sample.json"
DEFAULT_RESOURCES_DIR = COMPILER_DIR / "resources"
VALIDATOR_PATH = (
    REPO_ROOT / "content" / "storypack" / "validator" / "manifest.py"
)
FORMAL_AUDIO_DIR = DEFAULT_RESOURCES_DIR / "audio"


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


build_sample = _load_module("build_sample_under_test", COMPILER_PATH)
validator = _load_module("manifest_validator_under_test", VALIDATOR_PATH)


def write_pcm_wav_frames(path, frame_count, sample_rate=22050, frequency=440.0):
    """Write a valid mono 16-bit PCM WAV with an exact frame count."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for index in range(frame_count):
        value = int(
            12000 * math.sin(2.0 * math.pi * frequency * index / sample_rate)
        )
        frames.extend(int(value).to_bytes(2, "little", signed=True))
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(bytes(frames))


def write_pcm_wav(path, duration_ms, sample_rate=8000, frequency=440.0):
    """Write a small, valid mono 16-bit PCM WAV with a sine tone."""
    frame_count = sample_rate * duration_ms // 1000
    write_pcm_wav_frames(path, frame_count, sample_rate, frequency)


def expected_audio_metadata(raw_bytes, duration_ms):
    return {
        "size": len(raw_bytes),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "durationMs": duration_ms,
    }


class SampleCompilerTests(unittest.TestCase):
    def setUp(self):
        # Keep the temporary workspace inside tests/ so it stays writable under
        # sandboxed test runners; addCleanup removes it again.
        self.tmp = TESTS_DIR / f"tmp-{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.resources = self.tmp / "resources"
        self.audio_resources = self.resources / "audio"
        self.audio_resources.mkdir(parents=True)
        self.audio_durations = {
            "seg-001.wav": 250,
            "seg-002.wav": 500,
            "seg-003.wav": 750,
        }
        self._write_synthetic_resources()

    def _write_synthetic_resources(self):
        for name, duration_ms in self.audio_durations.items():
            write_pcm_wav(self.audio_resources / name, duration_ms)

    def _read_script(self):
        return json.loads(SAMPLE_SCRIPT_PATH.read_text(encoding="utf-8"))

    def _build(self, output_name="sample.zip", script_path=None):
        output = self.tmp / output_name
        result = build_sample.build_sample(
            script_path=script_path or SAMPLE_SCRIPT_PATH,
            resources_dir=self.resources,
            output_path=output,
        )
        return Path(result), output

    def test_sample_script_is_original_three_page_synthetic_fixture(self):
        script = self._read_script()
        self.assertEqual(script["title"], "池塘纸船")
        self.assertEqual(script["language"], "zh-CN")
        self.assertIn("原创", script["usageNotice"])
        self.assertIn("合成", script["usageNotice"])
        self.assertIn("测试", script["usageNotice"])
        self.assertIn("不引用任何外部素材", script["usageNotice"])
        self.assertIn("原创", script["rights"]["scope"])
        self.assertIn("合成", script["rights"]["scope"])
        self.assertIn("不引用任何外部素材", script["rights"]["scope"])
        self.assertIn("原创", script["sources"][0]["provenance"])
        self.assertIn("本机合成", script["sources"][0]["provenance"])
        self.assertIn("不引用任何外部素材", script["sources"][0]["provenance"])

        segments = script["segments"]
        self.assertEqual(len(segments), 3)
        self.assertEqual([segment["page"] for segment in segments], [1, 2, 3])
        self.assertEqual(
            [segment["audio"] for segment in segments],
            ["seg-001.wav", "seg-002.wav", "seg-003.wav"],
        )
        self.assertEqual(len({segment["segmentId"] for segment in segments}), 3)
        for segment in segments:
            self.assertTrue(segment["text"].strip())
            self.assertTrue(
                any("\u4e00" <= character <= "\u9fff" for character in segment["text"])
            )
            self.assertTrue((FORMAL_AUDIO_DIR / segment["audio"]).is_file())

    def test_build_has_three_pages_valid_manifest_and_valid_assets(self):
        result_path, output = self._build()
        self.assertEqual(result_path, output)
        self.assertTrue(output.is_file())

        with zipfile.ZipFile(output, "r") as archive:
            names = archive.namelist()
            self.assertEqual(
                names,
                [
                    "manifest.json",
                    "audio/seg-001.wav",
                    "audio/seg-002.wav",
                    "audio/seg-003.wav",
                ],
            )
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))

            # Manifest is valid even before extracting asset files.
            validated = validator.validate_manifest(manifest)
            self.assertEqual(validated["manifestVersion"], 1)
            self.assertEqual(manifest["title"], "池塘纸船")
            self.assertEqual(len(manifest["segments"]), 3)
            self.assertEqual(
                [segment["page"] for segment in manifest["segments"]], [1, 2, 3]
            )
            self.assertEqual(
                [segment["segmentId"] for segment in manifest["segments"]],
                ["seg-001", "seg-002", "seg-003"],
            )
            self.assertEqual(
                [segment["text"] for segment in manifest["segments"]],
                [segment["text"] for segment in self._read_script()["segments"]],
            )
            self.assertIn("原创", manifest["rights"]["scope"])
            self.assertIn("不引用任何外部素材", manifest["rights"]["scope"])
            self.assertIn(
                "不引用任何外部素材", manifest["sources"][0]["provenance"]
            )

            assets_by_path = {asset["path"]: asset for asset in manifest["assets"]}
            self.assertEqual(
                sorted(assets_by_path),
                [
                    "audio/seg-001.wav",
                    "audio/seg-002.wav",
                    "audio/seg-003.wav",
                ],
            )
            for name, duration_ms in self.audio_durations.items():
                raw = (self.audio_resources / name).read_bytes()
                asset = assets_by_path[f"audio/{name}"]
                self.assertEqual(
                    asset,
                    {"path": f"audio/{name}", **expected_audio_metadata(raw, duration_ms)},
                )
                self.assertEqual(archive.read(f"audio/{name}"), raw)

            for segment, name in zip(
                manifest["segments"],
                ["seg-001.wav", "seg-002.wav", "seg-003.wav"],
            ):
                self.assertEqual(segment["sourceId"], "p03-02-original-synthetic")
                self.assertEqual(
                    segment["audio"],
                    {
                        "asset": f"audio/{name}",
                        "startMs": 0,
                        "endMs": self.audio_durations[name],
                    },
                )

        extract_dir = self.tmp / "extracted"
        with zipfile.ZipFile(output, "r") as archive:
            archive.extractall(extract_dir)

        # Asset-file verification against the extracted pack root succeeds.
        validator.validate_manifest_file(
            extract_dir / "manifest.json",
            root=extract_dir,
            verify_files=True,
        )
        self.assertEqual(
            build_sample.inspect_wav(extract_dir / "audio" / "seg-002.wav").duration_ms,
            500,
        )

        # Tampering with an asset is detected by the validator's asset checks.
        with (extract_dir / "audio" / "seg-001.wav").open("ab") as handle:
            handle.write(b"\x00")
        with self.assertRaises(validator.ManifestValidationError):
            validator.validate_manifest_file(
                extract_dir / "manifest.json",
                root=extract_dir,
                verify_files=True,
            )

    def test_non_integral_millisecond_duration_stays_within_real_frames(self):
        # 117253 frames at 22050 Hz is 5317.596... ms. Declaring the rounded-up
        # 5318 ms makes the reader map round(5318 * 22050 / 1000) to 117262
        # frames, past the real 117253-frame end; 5317 ms maps to 117240.
        frame_count = 117253
        sample_rate = 22050
        audio_path = self.audio_resources / "seg-002.wav"
        write_pcm_wav_frames(audio_path, frame_count, sample_rate)
        self.audio_durations["seg-002.wav"] = 5317

        info = build_sample.inspect_wav(audio_path)
        self.assertEqual(info.frames, frame_count)
        self.assertEqual(info.sample_rate, sample_rate)
        self.assertEqual(info.duration_ms, 5317)
        self.assertLessEqual(
            info.duration_ms * sample_rate, frame_count * 1000
        )

        result_path, _output = self._build("duration-boundary.zip")
        with zipfile.ZipFile(result_path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        asset = next(
            item
            for item in manifest["assets"]
            if item["path"] == "audio/seg-002.wav"
        )
        segment = next(
            item
            for item in manifest["segments"]
            if item["segmentId"] == "seg-002"
        )
        self.assertEqual(asset["durationMs"], 5317)
        self.assertEqual(segment["audio"]["endMs"], 5317)
        mapped_end_frames = round(
            segment["audio"]["endMs"] * sample_rate / 1000
        )
        self.assertGreater(mapped_end_frames, 0)
        self.assertLessEqual(mapped_end_frames, frame_count)

    def test_low_sample_rate_boundary_duration_never_overruns_wav(self):
        cases = (
            (1, 1),
            (2, 3),
            (800, 3),
            (999, 2),
            (1000, 1),
        )
        for sample_rate, frame_count in cases:
            with self.subTest(sample_rate=sample_rate, frame_count=frame_count):
                wav_path = self.tmp / f"low-rate-{sample_rate}-{frame_count}.wav"
                write_pcm_wav_frames(wav_path, frame_count, sample_rate)
                info = build_sample.inspect_wav(wav_path)
                self.assertGreater(info.duration_ms, 0)
                self.assertLessEqual(
                    info.duration_ms * sample_rate, frame_count * 1000
                )
                mapped_frames = round(
                    info.duration_ms * sample_rate / 1000
                )
                self.assertGreater(mapped_frames, 0)
                self.assertLessEqual(mapped_frames, frame_count)

    def test_repeated_builds_are_byte_identical(self):
        output_a = self.tmp / "a.zip"
        output_b = self.tmp / "b.zip"
        build_sample.build_sample(
            script_path=SAMPLE_SCRIPT_PATH,
            resources_dir=self.resources,
            output_path=output_a,
        )
        build_sample.build_sample(
            script_path=SAMPLE_SCRIPT_PATH,
            resources_dir=self.resources,
            output_path=output_b,
        )
        bytes_a = output_a.read_bytes()
        self.assertEqual(bytes_a, output_b.read_bytes())

        # Rebuilding over the same output path is deterministic as well.
        build_sample.build_sample(
            script_path=SAMPLE_SCRIPT_PATH,
            resources_dir=self.resources,
            output_path=output_a,
        )
        self.assertEqual(bytes_a, output_a.read_bytes())

        with zipfile.ZipFile(output_a, "r") as archive:
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.create_system, 3)
                self.assertEqual(info.external_attr >> 16, 0o100644)

    def test_missing_input_fails_without_overwriting_existing_output(self):
        output = self.tmp / "existing.zip"
        sentinel = b"existing output must remain untouched"
        output.write_bytes(sentinel)
        (self.audio_resources / "seg-002.wav").unlink()

        with self.assertRaises(build_sample.BuildError):
            build_sample.build_sample(
                script_path=SAMPLE_SCRIPT_PATH,
                resources_dir=self.resources,
                output_path=output,
            )
        self.assertEqual(output.read_bytes(), sentinel)

        # The command-line entry point reports failure and preserves the file.
        exit_code = build_sample.main(
            [
                "--resources",
                str(self.resources),
                "--output",
                str(output),
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(output.read_bytes(), sentinel)

        # No temporary files are left behind next to the output.
        self.assertEqual(
            sorted(path.name for path in self.tmp.iterdir() if path.is_file()),
            ["existing.zip"],
        )

    def test_corrupt_inputs_fail_without_overwriting_existing_output(self):
        output = self.tmp / "existing.zip"
        sentinel = b"pre-existing package bytes"
        original_audio = {
            name: (self.audio_resources / name).read_bytes()
            for name in self.audio_durations
        }
        truncated_source = original_audio["seg-001.wav"]

        corrupt_payloads = {
            "empty": b"",
            "not-a-wav": b"this is not a WAV file at all\n",
            "truncated": truncated_source[: len(truncated_source) // 2],
            "bad-header": b"XXXX" + truncated_source[4:],
            "zero-frames": b"",
        }
        # Build a structurally valid header with an empty data chunk.
        empty_wav = self.tmp / "zero.wav"
        with wave.open(str(empty_wav), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(8000)
            writer.writeframes(b"")
        corrupt_payloads["zero-frames"] = empty_wav.read_bytes()

        for label, payload in corrupt_payloads.items():
            with self.subTest(corrupt=label):
                self._write_synthetic_resources()
                output.write_bytes(sentinel)
                (self.audio_resources / "seg-001.wav").write_bytes(payload)
                with self.assertRaises(build_sample.BuildError):
                    build_sample.build_sample(
                        script_path=SAMPLE_SCRIPT_PATH,
                        resources_dir=self.resources,
                        output_path=output,
                    )
                self.assertEqual(output.read_bytes(), sentinel)

        # A corrupt script is rejected before touching the output too.
        self._write_synthetic_resources()
        bad_script = self.tmp / "bad-script.json"
        bad_script.write_text("{not valid json", encoding="utf-8")
        output.write_bytes(sentinel)
        with self.assertRaises(build_sample.BuildError):
            build_sample.build_sample(
                script_path=bad_script,
                resources_dir=self.resources,
                output_path=output,
            )
        self.assertEqual(output.read_bytes(), sentinel)

    def test_default_resources_point_to_compiler_resources(self):
        self.assertEqual(
            build_sample.DEFAULT_RESOURCES.resolve(),
            DEFAULT_RESOURCES_DIR.resolve(),
        )
        self.assertEqual(DEFAULT_RESOURCES_DIR, COMPILER_DIR / "resources")

    def test_fixture_resources_can_still_be_built_when_passed_explicitly(self):
        output = self.tmp / "fixture-pack.zip"
        result_path = build_sample.build_sample(
            script_path=SAMPLE_SCRIPT_PATH,
            resources_dir=DEFAULT_RESOURCES_DIR,
            output_path=output,
        )
        self.assertEqual(Path(result_path), output)
        self.assertTrue(output.is_file())
        extract_dir = self.tmp / "fixture-extracted"
        with zipfile.ZipFile(output, "r") as archive:
            archive.extractall(extract_dir)
        manifest = validator.validate_manifest_file(
            extract_dir / "manifest.json",
            root=extract_dir,
            verify_files=True,
        )
        self.assertEqual(len(manifest["segments"]), 3)
        self.assertEqual(
            [segment["page"] for segment in manifest["segments"]], [1, 2, 3]
        )
        for asset in manifest["assets"]:
            source = DEFAULT_RESOURCES_DIR / Path(asset["path"])
            info = build_sample.inspect_wav(source)
            self.assertEqual(asset["size"], source.stat().st_size)
            self.assertEqual(
                asset["sha256"], hashlib.sha256(source.read_bytes()).hexdigest()
            )
            self.assertEqual(asset["durationMs"], info.duration_ms)


if __name__ == "__main__":
    unittest.main()
