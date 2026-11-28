import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ["2024-05-20T09:00:00", 0.2,
          {"Temperature C": [22.5, 22.6, 22.7], "Pump on": [False, False, True]}]


class VerifyExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.source = self.work / "plant.json"
        self.source.write_text(json.dumps(SOURCE), encoding="utf-8")

    def check(self, export_text, *args, name="export.csv"):
        export = self.work / name
        export.write_text(export_text, encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "verify_export.py"),
             str(self.source), str(export), *args],
            cwd=self.work, capture_output=True, text=True, timeout=5,
        )

    def test_accepts_analyzer_style_export(self):
        # Semicolon separated, decimal comma, a time column and a trailing unit
        # row are typical of a European ibaAnalyzer CSV export.
        result = self.check(
            "Time;Temperature C;Pump on\n"
            "20.05.2024 09:00:00,000;22,5;0\n"
            "20.05.2024 09:00:00,200;22,6;0\n"
            "20.05.2024 09:00:00,400;22,7;1\n"
            "s;;\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("3 sample(s) match", result.stdout)
        self.assertIn("start time: export 2024-05-20 09:00:00", result.stdout)

    def test_reports_value_interval_and_schema_problems(self):
        cases = {
            "value": ("Time;Temperature C;Pump on\n"
                      "20.05.2024 09:00:00,000;22,5;0\n"
                      "20.05.2024 09:00:00,200;22,6;0\n"
                      "20.05.2024 09:00:00,400;99,0;1\n", "differing sample"),
            "interval": ("Time;Temperature C;Pump on\n"
                         "20.05.2024 09:00:00,000;22,5;0\n"
                         "20.05.2024 09:00:00,500;22,6;0\n"
                         "20.05.2024 09:00:01,000;22,7;1\n", "interval"),
            "missing": ("Time;Temperature C\n"
                        "20.05.2024 09:00:00,000;22,5\n"
                        "20.05.2024 09:00:00,200;22,6\n"
                        "20.05.2024 09:00:00,400;22,7\n", "missing from the export"),
            "count": ("Time;Temperature C;Pump on\n"
                      "20.05.2024 09:00:00,000;22,5;0\n"
                      "20.05.2024 09:00:00,200;22,6;0\n", "sample count"),
            "text": ("Time;Temperature C;Pump on\n"
                     "20.05.2024 09:00:00,000;n/a;0\n"
                     "20.05.2024 09:00:00,200;22,6;0\n"
                     "20.05.2024 09:00:00,400;22,7;1\n", "not a number"),
        }
        for label, (csv_text, message) in cases.items():
            with self.subTest(label=label):
                result = self.check(csv_text)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)

    def test_tolerance_is_configurable(self):
        csv_text = ("Time;Temperature C;Pump on\n"
                    "20.05.2024 09:00:00,000;22,5001;0\n"
                    "20.05.2024 09:00:00,200;22,6;0\n"
                    "20.05.2024 09:00:00,400;22,7;1\n")
        self.assertEqual(self.check(csv_text).returncode, 1)
        self.assertEqual(self.check(csv_text, "--tolerance", "1e-3").returncode, 0)

    def test_unreadable_inputs_exit_2(self):
        result = self.check("not a table")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "verify_export.py"),
             str(self.work / "absent.json"), str(self.source)],
            cwd=self.work, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
