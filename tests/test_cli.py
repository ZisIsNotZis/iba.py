import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # Let the in-process failure test import the package from a subdirectory.
FIXTURE = ["2024-05-20T14:30:00", 0.5, {"Analog": [1.25, 2.5], "Digital": [True, False]}]
SENTINEL = b"do not replace me\n"


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def run_cli(self, *args):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        return subprocess.run(
            [sys.executable, "-B", "-m", "iba_py", *map(str, args)],
            cwd=self.work,
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )

    def assert_cli_failure(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_help_and_usage_errors(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--output", result.stdout)
        self.assert_cli_failure(self.run_cli(), "usage:")
        self.assert_cli_failure(self.run_cli("channels.txt"), ".json")
        self.assert_cli_failure(self.run_cli("channels.json", "extra"), "unrecognized arguments")

    def test_default_paths_append_suffixes(self):
        source = self.work / "channels.json"
        source.write_text(json.dumps(FIXTURE), encoding="utf-8")
        result = self.run_cli(source.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        dat = self.work / "channels.json.dat"
        self.assertTrue(dat.is_file())
        result = self.run_cli(dat.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        decoded = json.loads((self.work / "channels.json.dat.json").read_text(encoding="utf-8"))
        self.assertEqual(decoded, ["2024-05-20 14:30:00", *FIXTURE[1:]])

    def test_explicit_paths_override_defaults_and_replace_output_on_success(self):
        source = self.work / "channels.json"
        source.write_text(json.dumps(FIXTURE), encoding="utf-8")
        dat = self.work / "custom.dat"
        result = self.run_cli(source.name, "-o", dat.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.work / "channels.json.dat").exists())
        folder = self.work / "output folder"
        folder.mkdir()
        output = folder / "channel output.json"
        output.write_bytes(SENTINEL)
        result = self.run_cli("--output", output, dat.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.work / "custom.dat.json").exists())
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))[1:], FIXTURE[1:])

    def test_rejects_input_as_output_including_aliases(self):
        source = self.work / "channels.json"
        original = json.dumps(FIXTURE).encode()
        source.write_bytes(original)
        hardlink = self.work / "hardlink.dat"
        os.link(source, hardlink)
        symlink = self.work / "symlink.dat"
        symlink.symlink_to(source.name)
        for dest in (source, hardlink, symlink):
            with self.subTest(dest=dest):
                result = self.run_cli(source.name, "-o", dest.name)
                self.assert_cli_failure(result, "same file")
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(dest.read_bytes(), original)
        self.assertTrue(symlink.is_symlink())

    def test_invalid_dat_does_not_replace_or_create_output(self):
        self.assert_preserves_output("broken.dat", b"not a DAT file", "broken.dat")

    def test_compressed_inputs_report_wrapper_and_preserve_output(self):
        cases = [("gzip", gzip.compress(b"synthetic payload"))]
        for empty in (False, True):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                if not empty:
                    archive.writestr("payload.dat", b"synthetic payload")
            cases.append(("ZIP", stream.getvalue()))
        for wrapper, raw in cases:
            with self.subTest(wrapper=wrapper, size=len(raw)):
                self.assert_preserves_output("wrapped.dat", raw, f"{wrapper}-wrapped")
                result = self.run_cli("wrapped.dat")
                self.assert_cli_failure(result, "extract the DAT first")

    def test_invalid_json_does_not_replace_or_create_output(self):
        for source_name, original, message in (
            ("syntax.json", b"[", "syntax.json"),
            ("shape.json", b"{}", "list of [begin, interval, channels]"),
            ("invalid.json", json.dumps(["not a date", *FIXTURE[1:]]).encode(), "invalid.json"),
        ):
            with self.subTest(source=source_name):
                self.assert_preserves_output(source_name, original, message)
                (self.work / source_name).unlink()

    def assert_preserves_output(self, source_name, original, message):
        source = self.work / source_name
        source.write_bytes(original)
        output = self.work / "existing-output"
        output.write_bytes(SENTINEL)
        result = self.run_cli(source.name, "-o", output.name)
        self.assert_cli_failure(result, message)
        self.assertEqual(output.read_bytes(), SENTINEL)
        self.assertEqual(source.read_bytes(), original)
        self.assert_cli_failure(self.run_cli(source.name), message)
        self.assertEqual({p.name for p in self.work.iterdir()}, {source.name, output.name})

    def test_decoded_json_is_valid_cli_input(self):
        source = self.work / "channels.json"
        source.write_text(json.dumps(FIXTURE), encoding="utf-8")
        self.assertEqual(self.run_cli(source.name).returncode, 0)
        first_dat = self.work / "channels.json.dat"
        first_json = self.work / "channels.dat.json"
        result = self.run_cli(first_dat.name, "-o", first_json.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(first_json.read_text(encoding="utf-8")),
                         ["2024-05-20 14:30:00", *FIXTURE[1:]])
        second_dat = self.work / "roundtrip.dat"
        result = self.run_cli(first_json.name, "-o", second_dat.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_cli(second_dat.name, "-o", "roundtrip.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(first_dat.read_bytes(), second_dat.read_bytes())
        self.assertEqual((self.work / "roundtrip.json").read_bytes(), first_json.read_bytes())

    def test_file_system_errors_are_readable_and_leave_no_debris(self):
        result = self.run_cli("missing.json")
        self.assert_cli_failure(result, "missing.json")
        self.assertNotIn("Traceback", result.stderr)
        source = self.work / "channels.json"
        source.write_text(json.dumps(FIXTURE), encoding="utf-8")
        folder = self.work / "folder"
        folder.mkdir()
        for output in (folder, folder / "no-such-dir" / "out.dat"):
            with self.subTest(output=output.name):
                self.assert_cli_failure(self.run_cli(source.name, "-o", output), str(output))
                self.assertEqual(sorted(p.name for p in folder.iterdir()), [])
        self.assertEqual({p.name for p in self.work.iterdir()}, {source.name, folder.name})

    def test_late_writer_failure_cleans_up_staged_output(self):
        from iba_py.__main__ import main

        source = self.work / "channels.json"
        source.write_text(json.dumps(FIXTURE), encoding="utf-8")
        output = self.work / "existing.dat"
        output.write_bytes(SENTINEL)

        def failing_enc(stream, *_):
            stream.write(b"partial DAT")
            raise ValueError("late writer failure")

        with patch("iba_py.__main__.enc", failing_enc), patch("sys.stderr", io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as outcome:
                main([str(source), "-o", str(output)])
        self.assertNotEqual(outcome.exception.code, 0)
        self.assertIn("late writer failure", stderr.getvalue())
        self.assertEqual(output.read_bytes(), SENTINEL)
        self.assertEqual({p.name for p in self.work.iterdir()}, {source.name, output.name})


if __name__ == "__main__":
    unittest.main()
