"""Batch edge cases: row locations in errors, delimiter detection, and safe output handling."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev.batch import load_batch_records, load_batch_records_with_locations, run_batch_file
from jev.validation import JevValidationError

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples" / "inputs"


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "jev", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )


class TestBatchEdgeCases(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, data) -> Path:
        path = self.tmp / name
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8")
        return path

    def test_example_outputs_unchanged(self) -> None:
        out = self.tmp / "csv.jsonl"
        run_batch_file(EXAMPLES_DIR / "inquiry_triage_batch.csv", out, output_format="jsonl")
        expected = (REPO_ROOT / "examples" / "outputs" / "inquiry_triage_batch_csv.jsonl").read_text(encoding="utf-8")
        self.assertEqual(out.read_text(encoding="utf-8"), expected)

    def test_semicolon_and_tab_csv_match_comma_csv(self) -> None:
        comma = self.write("comma.csv", "company,industry\nA Co,CNC machining\n")
        semi = self.write("semi.csv", "company;industry\nA Co;CNC machining\n")
        tab = self.write("tab.csv", "company\tindustry\nA Co\tCNC machining\n")
        quoted = self.write("quoted.csv", 'notes,industry\n"call; later; maybe",CNC machining\n')
        base = load_batch_records(comma)
        self.assertEqual(load_batch_records(semi), base)
        self.assertEqual(load_batch_records(tab), base)
        self.assertEqual(load_batch_records(quoted)[0]["crm"]["notes"], "call; later; maybe")

    def test_invalid_record_reports_location_and_writes_nothing(self) -> None:
        src = self.write(
            "bad.jsonl",
            '{"crm": {"company": "A Co"}}\n{"email": "not an object"}\n',
        )
        out = self.tmp / "out.jsonl"
        with self.assertRaises(JevValidationError) as ctx:
            run_batch_file(src, out)
        self.assertIn("line 2", str(ctx.exception))
        self.assertIn("no output written", str(ctx.exception))
        self.assertFalse(out.exists())

    def test_failed_rerun_keeps_previous_output(self) -> None:
        good = self.write("good.jsonl", '{"crm": {"company": "A Co"}}\n')
        bad = self.write("bad.jsonl", '{"crm": 5}\n')
        out = self.tmp / "out.jsonl"
        run_batch_file(good, out)
        before = out.read_text(encoding="utf-8")
        with self.assertRaises(JevValidationError):
            run_batch_file(bad, out)
        self.assertEqual(out.read_text(encoding="utf-8"), before)
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.endswith(".tmp")], [])

    def test_jsonl_syntax_error_reports_line(self) -> None:
        src = self.write("broken.jsonl", '{"crm": {"company": "A"}}\n{broken\n')
        with self.assertRaises(ValueError) as ctx:
            load_batch_records(src)
        self.assertIn("line 2", str(ctx.exception))

    def test_json_array_non_object_reports_index(self) -> None:
        src = self.write("list.json", '[{"crm": {"company": "A"}}, 5]')
        with self.assertRaises(ValueError) as ctx:
            load_batch_records(src)
        self.assertIn("item 2", str(ctx.exception))

    def test_csv_locations_skip_blank_lines(self) -> None:
        src = self.write("mid.csv", "company,industry\nA,CNC\n\n\nB,sheet metal\n")
        locs = [r.location for r in load_batch_records_with_locations(src)]
        self.assertEqual(locs, ["CSV row 1 (line 2)", "CSV row 2 (line 5)"])

    def test_duplicate_csv_headers_rejected(self) -> None:
        src = self.write("dup.csv", "company,Company,industry\nA,B,CNC\n")
        with self.assertRaises(ValueError) as ctx:
            load_batch_records(src)
        self.assertIn("duplicate CSV column", str(ctx.exception))

    def test_extra_csv_columns_kept_in_notes(self) -> None:
        src = self.write("extra.csv", "company,industry\nA,CNC,extra1,extra2\n")
        crm = load_batch_records(src)[0]["crm"]
        self.assertEqual(crm["notes"], "extra_columns: extra1; extra2")

    def test_non_utf8_file_gives_clear_error(self) -> None:
        src = self.write("gbk.csv", b"company,industry\n\xb9\xab\xcb\xbe,CNC\n")
        proc = run_cli("batch", "-i", str(src), "-o", str(self.tmp / "o.jsonl"))
        self.assertEqual(proc.returncode, 2)
        err = json.loads(proc.stderr)
        self.assertIn("not valid UTF-8", err["message"])
        self.assertNotIn("Traceback", proc.stderr)

    def test_missing_input_and_directory_paths_are_clean_errors(self) -> None:
        proc = run_cli("batch", "-i", str(self.tmp / "missing.csv"), "-o", str(self.tmp / "o.jsonl"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not found", json.loads(proc.stderr)["message"])
        self.assertNotIn("Traceback", proc.stderr)

        adir = self.tmp / "folder.csv"
        adir.mkdir()
        proc = run_cli("batch", "-i", str(adir), "-o", str(self.tmp / "o.jsonl"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("directory", json.loads(proc.stderr)["message"])

        src = self.write("ok.csv", "subject,body\nRFQ,need quote\n")
        outdir = self.tmp / "outdir"
        outdir.mkdir()
        proc = run_cli("batch", "-i", str(src), "-o", str(outdir))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("directory", json.loads(proc.stderr)["message"])

        proc = run_cli("triage", "-i", str(self.tmp / "nope.json"))
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_output_equal_to_input_is_refused(self) -> None:
        src = self.write("same.csv", "subject,body\nRFQ,need quote\n")
        proc = run_cli("batch", "-i", str(src), "-o", str(src))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("refusing to overwrite", json.loads(proc.stderr)["message"])
        self.assertEqual(src.read_text(encoding="utf-8"), "subject,body\nRFQ,need quote\n")

    def test_empty_batch_reports_warning(self) -> None:
        src = self.write("header.csv", "company,industry,body\n")
        proc = run_cli("batch", "-i", str(src), "-o", str(self.tmp / "o.jsonl"))
        self.assertEqual(proc.returncode, 0)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["processed_rows"], 0)
        self.assertTrue(summary["warnings"])


if __name__ == "__main__":
    unittest.main()
