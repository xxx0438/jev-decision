"""Fixes for the 22767af challenge review and independent final verification.

All data fictional. Each row is exported on its own, so known names from other rows cannot help.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jev import consented_export as ce
from jev import inquiry_store as store

PETER = "Peter <p-fixture@x-fixture.example>"
ANJA = "Anja <anja-fixture@w-fixture.example>"

# (label, body, sender, company, identifiers that must not remain, expected body or None)
CASES = (
    # 1. Middle initial without a dot (regression against ee4b7ca).
    ("mi contact", "Please contact Peter J Novak", PETER, "", ("Novak", " J "), None),
    ("mi colleague", "My colleague Peter J Novak will follow up.", PETER, "", ("Novak",), None),
    ("mi attn", "Attn: Peter J Novak", PETER, "", ("Novak",), None),
    ("mi two initials", "Please contact Peter J R Novak", PETER, "", ("Novak", " J ", " R "), None),
    ("mi particle", "Please contact Klaus J von Stein", "Klaus <k-fixture@x-fixture.example>", "", ("Stein", "von", " J "), None),
    ("mi anja", "My colleague Anja J Weiss will follow up.", "Anja", "", ("Weiss", " J "), None),
    ("mi upper", "My colleague ANJA J WEISS will follow up.", "Anja", "", ("WEISS", " J "), None),
    ("mi lower surname", "My colleague Anja J weiss will follow up.", "Anja", "", ("weiss", " J "), None),
    ("mi greta", "Please ask Greta K Brenner.", "Greta", "", ("Brenner", " K "), None),
    ("mi full known", "Please contact Peter J Novak", "Peter Novak <p-fixture@x-fixture.example>", "", ("Novak", " J "), "Please contact [PERSON]"),
    ("mi two dotted", "Please contact Peter J. R. Novak", PETER, "", ("Novak", "R."), None),
    ("mi dotted joined", "Please contact Peter J.R. Novak", PETER, "", ("Novak", "R."), None),
    ("mi dotted full known", "Please contact Peter J. Novak", "Peter Novak <p-fixture@x-fixture.example>", "", ("Novak", "J."), None),
    ("mi later surname", "My colleague Anja J Weiss will follow up. Weiss is away.", "Anja", "", ("Weiss",), None),
    # 2. Sentence boundary: the next sentence keeps its boundary and its full name is replaced.
    ("sb email style", "Contact [EMAIL] style. Peter Novak will follow up.", "", "", ("Peter", "Novak"), "Contact [EMAIL] style. [PERSON] will follow up."),
    ("sb look at", "Look at example dot com style. Peter Novak will follow up.", "", "", ("Peter", "Novak"), "Look at example dot com style. [PERSON] will follow up."),
    ("sb known", "Please contact Anja. Peter Novak will follow up.", ANJA, "", ("Peter", "Novak"), "Please contact [PERSON]. [PERSON] will follow up."),
    ("sb replied", "Anja replied yesterday. Peter Novak will follow up.", "Anja", "", ("Peter", "Novak"), "[PERSON] replied yesterday. [PERSON] will follow up."),
    # 3. Same class of surname leaks.
    ("apos lower", "My colleague Anja d'Arcy will follow up.", ANJA, "", ("Arcy", "d'"), None),
    ("apos lower curly", "My colleague Anja d\u2019Arcy will follow up.", "Anja", "", ("Arcy",), None),
    ("apos backtick", "My colleague Anja O" + chr(96) + "Brien will follow up.", ANJA, "", ("Brien",), None),
    ("nbsp", "My colleague Anja\u00a0Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("nnbsp", "My colleague Anja\u202fWeiss will follow up.", "Anja", "", ("Weiss",), None),
    ("thin", "My colleague Anja\u2009Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("zwsp", "My colleague Anja\u200b Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("zwsp 2", "My colleague Anja \u200bWeiss will follow up.", ANJA, "", ("Weiss",), None),
    ("paren", "My colleague Anja (Weiss) will follow up.", "Anja", "", ("Weiss",), None),
    ("slash", "My colleague Anja / Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("hyphen spaced", "My colleague Anja - Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("en dash", "My colleague Anja \u2013 Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("semicolon", "My colleague Anja; Weiss will follow up.", "Anja", "", ("Weiss",), None),
    ("surname paren given", "Weiss (Anja) will follow up.", "Anja", "", ("Weiss",), None),
    ("underscore", "Please contact peter_novak", PETER, "", ("novak", "peter"), None),
    ("quoted nickname", 'Please contact Peter "Jim" Novak', PETER, "", ("Novak", "Jim"), None),
    ("paren nickname", "Please contact Peter (Jim) Novak", PETER, "", ("Novak", "Jim"), None),
    ("bracketed known", "[Anja Weiss] wrote.", "Anja Weiss <a-fixture@w-fixture.example>", "", ("Anja", "Weiss"), None),
    # Broader gaps improved locally.
    ("de herr", "Sehr geehrter Herr M\u00fcller,", "", "", ("M\u00fcller",), "Sehr geehrter Herr [PERSON],"),
    ("de frau", "Sehr geehrte Frau Schmidt,", "", "", ("Schmidt",), None),
    ("de hallo", "Hallo Herr Fischer,", "", "", ("Fischer",), None),
    ("de guten tag", "Guten Tag, Frau Becker,", "", "", ("Becker",), None),
    ("nl", "Geachte heer Jansen,", "", "", ("Jansen",), None),
    ("es", "Estimado Sr. Garc\u00eda,", "", "", ("Garc\u00eda",), None),
    ("it", "Gentile Sig. Rossi,", "", "", ("Rossi",), None),
    ("fr", "Bonjour Monsieur Dupont,", "", "", ("Dupont",), None),
    ("de known surname", "Sehr geehrter Herr M\u00fcller,", "M\u00fcller <m-fixture@x-fixture.example>", "", ("M\u00fcller",), "Sehr geehrter Herr [PERSON],"),
    ("obf (a)", "peter (a) example.com", "", "", ("peter",), "[EMAIL]"),
    ("obf (A)", "peter (A) example.com", "", "", ("peter",), "[EMAIL]"),
    ("obf [a]", "peter[a]example.com", "", "", ("peter",), "[EMAIL]"),
    ("obf fullwidth", "peter\uff08a\uff09example.com", "", "", ("peter",), "[EMAIL]"),
    ("obf #", "peter#example.com", "", "", ("peter",), "[EMAIL]"),
    ("obf (a) dot", "peter (a) example (dot) com", "", "", ("peter",), "[EMAIL]"),
    ("list last first", "Contact: Novak, Peter and Weiss, Anja", "", "", ("Novak", "Peter", "Weiss", "Anja"), None),
)

KEEP = (
    "Look at example dot com style",
    "\u82cf\u5dde\u5de5\u5382\u9700\u8981\u62a5\u4ef7",
    "\u5b81\u6ce2\u6a21\u5177\u9700\u8981 500 \u4ef6",
    "\u4e0a\u6d77\u4ed3\u5e93\u9700\u8981\u8865\u8d27",
    "\u5e7f\u5dde\u4ea4\u8d27\u9700\u8981\u786e\u8ba4",
    "\u94dd\u677f\uff08\u91c7\u8d2d\uff09",
    "\u6837\u54c1\uff08\u9500\u552e\uff09",
    "Our buyer is interested.",
    "Hello, Good Morning here from our team",
    "Sehr geehrte Damen und Herren,",
    "Sender: unknown",
    "Sender: none",
    "Contact angle 30 degrees",
    "Please contact FedEx.",
)


class ConsentedExport22767afFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _export_one(self, subject, body, sender, company):
        db = self.dir / f"inq-{len(list(self.dir.iterdir()))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject=subject, body=body, sender=sender, company=company, source_name="fictional_22767af")
        finally:
            conn.close()
        ce.agree(str(db), confirmed=True)
        out = db.with_suffix(".json")
        ce.export_inquiryos(str(db), out)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_each_case_exported_alone_is_clean(self):
        for label, body, sender, company, idents, expected in CASES:
            with self.subTest(label):
                doc = self._export_one("RFQ", body, sender, company)
                got = doc["records"][0]["input"]["body"]
                for ident in idents:
                    self.assertNotIn(ident, got, f"{label}: {ident!r} left in {got!r}")
                if expected is not None:
                    self.assertEqual(got, expected, label)
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0,
                                 (label, got, doc["residual_identifier_check"]))
                self.assertIs(doc["deidentified"], True, label)

    def test_yesterday_is_not_treated_as_surname(self):
        doc = self._export_one("yesterday", "Anja replied yesterday. Yesterday we shipped.", "Anja", "")
        self.assertEqual(doc["records"][0]["input"]["body"], "[PERSON] replied yesterday. Yesterday we shipped.")

    def test_kept_business_text_is_not_over_redacted(self):
        for i, text in enumerate(KEEP):
            with self.subTest(text):
                sender = "Anja" if text.startswith("Anja") else ""
                doc = self._export_one(f"keep-{i}", text, sender, "")
                self.assertEqual(doc["records"][0]["input"]["body"], text)
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0,
                                 (text, doc["residual_identifier_check"]))

    def test_self_introduction_keeps_the_contraction(self):
        for text, expected in (
            ("Anja weiss nicht", "[PERSON] weiss nicht"),
            ("I'm Sarah Connor from Cyberdyne Systems.", "I'm [PERSON] from [COMPANY]."),
            ("I'm Peter Novak.", "I'm [PERSON]."),
            ("I’m Peter Novak.", "I’m [PERSON]."),
        ):
            with self.subTest(text):
                sender = "Anja" if text.startswith("Anja") else ""
                doc = self._export_one("intro", text, sender, "")
                self.assertEqual(doc["records"][0]["input"]["body"], expected)

    def test_company_like_city_names_still_replaced(self):
        for text in ("\u5b81\u6ce2\u6d77\u5929\u5851\u673a\u9700\u8981 500 \u4ef6", "\u82cf\u5dde\u660e\u8f89 \u9700\u8981\u62a5\u4ef7"):
            doc = self._export_one("cn", text, "", "")
            self.assertIn("[COMPANY]", doc["records"][0]["input"]["body"], text)
        doc = self._export_one("cn role", "\u738b\u5f3a\uff08\u91c7\u8d2d\uff09", "", "")
        self.assertNotIn("\u738b\u5f3a", doc["records"][0]["input"]["body"])

    def test_residual_check_flags_initial_and_surname_after_placeholder(self):
        for text in (
            "Please contact [PERSON] J Novak",
            "Please contact [PERSON] J [PERSON]",
            "Please contact [PERSON] J. Novak",
            "[PERSON] J. [PERSON]",
            "[PERSON] J R Novak",
            "My colleague [PERSON] d'Arcy will follow up.",
            "[PERSON] (Weiss)",
            "Weiss ([PERSON])",
            "[PERSON] / Weiss",
            "[PERSON]\u00a0Weiss",
            "[PERSON]; Weiss",
            "[PERSON] - Weiss",
        ):
            with self.subTest(text):
                doc = ce.make_document("inquiryos", [{"input": {"body": text}}], {})
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0, text)
                self.assertIs(doc["deidentified"], False)
        for text in ("Sender: unknown", "Sender: none", "Sender: n/a", "[PERSON] I think we can ship.",
                     "My colleague [PERSON] will follow up."):
            with self.subTest(text):
                self.assertEqual(ce.residual_scan([text]), [], text)

    def test_pronoun_i_is_not_a_middle_initial(self):
        red = ce.Redactor()
        red.add_known("Anja", "[EMAIL]")
        self.assertEqual(red.text("Anja I think we can ship."), "[PERSON] I think we can ship.")

    def test_default_off_and_license(self):
        db = self.dir / "fresh.db"
        self.assertFalse(ce.status(str(db))["export_enabled"])
        self.assertEqual(ce.status(str(db))["default"], "off")
        root = Path(__file__).resolve().parent.parent
        license_text = (root / "LICENSE").read_text(encoding="utf-8")
        notice = (root / "NOTICE").read_text(encoding="utf-8")
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", license_text)
        self.assertIn("AGPL-3.0-only", notice)
        self.assertIn("MachineryAEO", notice)


if __name__ == "__main__":
    unittest.main()
