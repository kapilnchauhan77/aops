import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "aops"


class CoverageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registry = self.root / "no-registry"
        self.expected = self.root / "expected-fixture.csv"
        self.results = self.root / "results-fixture.csv"

    def cli(self, *options, code=0):
        env = dict(HOME=str(self.root), AOPS_HOME=str(self.registry), PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, str(SCRIPT), "coverage", "--expected", str(self.expected),
                                 "--results", str(self.results), *options], cwd=self.root, env=env,
                                capture_output=True, encoding="utf-8", timeout=5)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        self.assertFalse(self.registry.exists())
        if code == 2:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr)
            for private in (str(self.root), "private-value", "Traceback"):
                self.assertNotIn(private, result.stderr)
        else:
            self.assertEqual(result.stderr, "")
        return result.stdout

    def fixtures(self, expected, results):
        self.expected.write_bytes(expected.encode("utf-8"))
        self.results.write_bytes(results.encode("utf-8"))

    def test_switched_id_with_identical_row_counts(self):
        self.fixtures("id\nalpha\n001\n", "id,decision\nalpha,private-value\n1,yes\n")
        report = json.loads(self.cli("--json", code=1))
        self.assertEqual(report, dict(ok=False, expected_ids=2, result_rows=2, valid_decisions=1,
                                      missing_ids=1, duplicate_ids=0, unexpected_ids=1,
                                      blank_id_rows=0, invalid_decision_rows=0))
        summary = self.cli(code=1)
        for private in ("alpha", "001", "private-value", str(self.root)):
            self.assertNotIn(private, summary)

    def test_custom_columns_bom_crlf_multiline_and_leading_zeros(self):
        self.fixtures('\ufeff Key ,Extra\r\n 001 ,a\r\n1,b\r\n"A,B",c\r\n',
                      '\ufeff Status ,Evidence, Key \r\n pass ,"first, line\r\n\r\nsecond",001\r\n'
                      '\r\nreview,"a ""quote""",1\r\npass,x," A,B "\r\n')
        report = json.loads(self.cli("--id-column", " Key ", "--decision-column", " Status ",
                                     "--allow", " pass ", "--allow", "review", "--json"))
        self.assertEqual(report, dict(ok=True, expected_ids=3, result_rows=3, valid_decisions=3,
                                      missing_ids=0, duplicate_ids=0, unexpected_ids=0,
                                      blank_id_rows=0, invalid_decision_rows=0))

    def test_duplicates_and_invalid_rows_are_counted_independently(self):
        self.fixtures("id\nA\nB\nC\nD\n", "id,decision\nA,pass\n A , pass \nB,Pass\nC, \n"
                      "z,private-value\nz, pass\n,\n ,pass\n")
        report = json.loads(self.cli("--allow", "pass", "--show-ids", "--json", code=1))
        self.assertEqual(report, dict(ok=False, expected_ids=4, result_rows=8, valid_decisions=0,
                                      missing_ids=1, duplicate_ids=2, unexpected_ids=1,
                                      blank_id_rows=2, invalid_decision_rows=4,
                                      details=dict(missing=["D"], duplicate=["A", "z"],
                                                   unexpected=["z"], invalid=["B", "C", "z"])))

    def test_ids_are_case_sensitive_and_text_details_escape_controls(self):
        self.fixtures('id\n"x\n\x1b"\na\nA\n', "id,decision\na,pass\nZ,pass\n")
        report = self.cli("--show-ids", code=1)
        self.assertIn(json.dumps(["A", "x\n\x1b"]), report)
        self.assertIn(json.dumps(["Z"]), report)
        self.assertNotIn("\x1b", report)

    def test_long_quoted_evidence_does_not_change_coverage(self):
        evidence = 'a,"b"\n' * 36000
        self.fixtures("id\nA\n", 'id,decision,notes\nA,pass,"' + evidence.replace('"', '""') + '"\n')
        self.assertTrue(json.loads(self.cli("--json"))["ok"])

    def test_json_details_escape_control_and_direction_characters(self):
        raw = "a\u009b31m\u202eb"
        self.fixtures("id\n" + raw + "\n", "id,decision\n")
        result = self.cli("--json", "--show-ids", code=1)
        self.assertNotIn("\u009b", result)
        self.assertNotIn("\u202e", result)
        self.assertEqual(json.loads(result)["details"]["missing"], [raw])

    def test_header_only_results_are_missing_coverage(self):
        self.fixtures("\nid\nalpha\n", "\nid,decision\n\n")
        report = json.loads(self.cli("--json", code=1))
        self.assertEqual(report, dict(ok=False, expected_ids=1, result_rows=0, valid_decisions=0,
                                      missing_ids=1, duplicate_ids=0, unexpected_ids=0,
                                      blank_id_rows=0, invalid_decision_rows=0))

    def test_unusable_expected_input(self):
        for expected in ("", "id\n", "id\n \n", "id\nalpha\n alpha \n", "other\nalpha\n",
                         "id, id \nalpha,private-value\n", "id, \nalpha,private-value\n"):
            with self.subTest(expected=expected):
                self.fixtures(expected, "id,decision\nalpha,pass\n")
                self.cli("--json", code=2)

    def test_unusable_results_input(self):
        for results in (b"", b"id\nalpha\n", b"id,Decision\nalpha,private-value\n",
                        b"id,decision\nalpha,pass\n \n", b"id,decision\nalpha,pass,private-value\n",
                        b'id,decision\nalpha,"private-value"extra\n', b'id,decision\nalpha,"private-value\n',
                        b'id,decision,evidence\nalpha,pass,private-"value\n',
                        b"id,decision,evidence\nalpha,pass,private-value\x00\n",
                        b"id,decision,evidence\nalpha,pass,private-value\xff\n"):
            with self.subTest(results=results):
                self.expected.write_bytes(b"id\nalpha\n")
                self.results.write_bytes(results)
                self.cli("--show-ids", code=2)

    def test_missing_and_nonregular_files(self):
        self.expected.write_bytes(b"id\nalpha\n")
        self.cli(code=2)
        self.results.mkdir()
        self.cli(code=2)
        self.results.rmdir()
        os.mkfifo(self.results)
        self.cli(code=2)

    def test_invalid_options_do_not_echo_values(self):
        self.fixtures("id\nalpha\n", "id,decision\nalpha,pass\n")
        for options in (("--id-column", " "), ("--decision-column", " id "), ("--allow", " "),
                        ("--allow",), ("--unknown", "private-value")):
            with self.subTest(options=options):
                self.cli(*options, code=2)


if __name__ == "__main__":
    unittest.main()
