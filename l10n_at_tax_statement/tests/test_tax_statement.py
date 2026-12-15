# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import FinanzOnlineCase


@tagged("post_install", "-at_install")
@freeze_time("2026-11-29")
class TestVatStatement(FinanzOnlineCase):
    def test_schema_cutover_and_snapshot(self):
        for month, sales, acquisition, version in [
            (4, "20_code022", "20", "01_2022"),
            (7, "49_code124", "49", "07_2026"),
        ]:
            with self.subTest(month=month):
                day = f"2026-{month:02}-01"
                invoice = self._invoice(day, f"sales_{sales}", 100)
                self._invoice(day, f"purchase_eu_{acquisition}", 200, "in_invoice")
                self._invoice(day, f"sales_{sales}", 50, post=False)
                statement = self._statement(day, period="quarter")
                root = self._complete_xml(statement)
                self.assertTrue(statement._xml_format()[2].endswith(f"{version}.xsd"))
                self.assertEqual(root.findtext(".//ZRBIS"), f"2026-{month + 2:02}")
                self.assertEqual(root.findtext(".//KZ000"), "100.00")
                self.assertEqual(root.findtext(".//KZ070"), "200.00")
                input_tax = "40.00" if month == 4 else "9.80"
                self.assertEqual(root.findtext(".//KZ065"), input_tax)
                for code, amount in (
                    ("022" if month == 4 else "124", "100.00"),
                    ("072" if month == 4 else "125", "200.00"),
                ):
                    self.assertEqual(root.findtext(f".//KZ{code}"), amount)
                line = statement.line_ids.filtered(lambda item: item.code == "KZ000")
                self.assertEqual(line.move_line_ids, invoice.invoice_line_ids)
                payload = statement.xml_file
                self._invoice(day, f"sales_{sales}", 30)
                self.assertEqual(line.amount, 100)
                self.assertEqual(statement.xml_file, payload)
                with self.assertRaises(UserError):
                    statement.date_from = "2026-01-01"
                self.assertIn("download=true", statement.action_download()["url"])

    def test_rules_and_xsd_failures(self):
        statement = self._statement()
        for amounts, error in [
            ({"000": 0, "011": 1}, "Tax-exempt"),
            ({"000": 1}, "Sales bases"),
            ({"000": 0, "065": 1}, "require KZ070"),
            ({"000": 0, "070": 1, "071": 2}, "may not exceed KZ070"),
            ({"000": 0, "070": 1}, "Acquisition bases"),
            ({"000": 0, "066": 1}, "KZ066 requires"),
            ({"000": 1, "020": 1}, "VST and KZ020"),
            ({"000": 1, "124": 1}, "July 2026"),
            ({"000": 0, "060": -1}, "FinanzOnline XML validation failed"),
        ]:
            lines = [
                {"code": f"KZ{key}", "amount": amount}
                for key, amount in amounts.items()
            ]
            with self.subTest(error=error), self.assertRaisesRegex(UserError, error):
                statement._build_xml(lines)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.company.l10n_at_fastnr = "invalid"
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._statement("2026-06-02")
        with self.assertRaisesRegex(UserError, "still open"):
            self._statement("2026-11-01").action_complete()

    def test_zero_and_company_access(self):
        self.company.write(
            {
                "l10n_at_submitter_fastnr": "012345678",
                "l10n_at_customer_info": "Prüfung & Test",
            }
        )
        statement = self._statement()
        root = self._complete_xml(statement)
        self.assertEqual(root.findtext(".//KZ000"), "0.00")
        self.assertEqual(root.findtext(".//IDENTIFIKATIONSBEGRIFF"), "012345678")
        self.assertEqual(root.findtext(".//FASTNR"), "010000010")
        self.assertEqual(root.findtext(".//KUNDENINFO"), "Prüfung & Test")
        other_company = self.env.ref("base.main_company")
        user = new_test_user(
            self.env,
            login="vat-test-other",
            groups="account.group_account_user",
            company_id=other_company.id,
            company_ids=[Command.set(other_company.ids)],
        )
        other_statement = statement.with_user(user).with_context(
            allowed_company_ids=other_company.ids
        )
        other_line = statement.line_ids.with_env(other_statement.env)
        with self.assertRaises(AccessError):
            other_statement.action_download()
        with self.assertRaises(AccessError):
            other_line.action_journal_items()
        statement.action_reopen()
        self.assertEqual(statement.state, "draft")
        self.assertFalse(statement.line_ids)
        statement.apply_credit = True
        self.assertEqual(self._complete_xml(statement).findtext(".//ARE"), "J")
        statement.action_mark_submitted()
        self.assertTrue(statement.is_submitted)
        statement.action_reopen()
        self.assertTrue(statement.has_submission)
        self.assertFalse(statement.is_submitted)
        self.assertFalse(statement.apply_credit)
        with self.assertRaisesRegex(UserError, "correction status"):
            statement.is_correction = False
        statement.apply_credit = True
        with self.assertRaisesRegex(UserError, "ARE is unavailable"):
            statement.action_complete()
        statement.apply_credit = False
        self.assertIsNone(self._complete_xml(statement).findtext(".//ARE"))

    def test_overlapping_month_and_quarter(self):
        quarter = self._statement("2026-01-01", period="quarter")
        month = self._statement("2026-02-01")
        quarter.action_complete()
        with self.assertRaisesRegex(UserError, "overlaps"):
            month.action_complete()
        quarter.action_reopen()
        month.action_complete()
        with self.assertRaisesRegex(UserError, "overlaps"):
            quarter.action_complete()
        month.action_mark_submitted()
        month.action_reopen()
        with self.assertRaisesRegex(UserError, "overlaps"):
            quarter.action_complete()
        self._statement("2026-04-01", period="quarter").action_complete()
        self._statement("2026-07-01").action_complete()

    def test_reverse_charge_and_partial_refund(self):
        tax = "purchase_rev_charge_19_2_25_5"
        self._invoice("2026-06-05", tax, 150, "in_invoice")
        self._invoice("2026-06-06", tax, 40, "in_refund")
        root = self._complete_xml(self._statement())
        self.assertEqual(root.findtext(".//KZ057"), "22.00")
        self.assertEqual(root.findtext(".//KZ066"), "22.00")

    def test_kz076_and_kz077_require_distinct_bases(self):
        tax = "purchase_eu_xx_code076"
        invoice = self._invoice("2026-05-05", tax, 100, "in_invoice")
        with self.assertRaisesRegex(UserError, re.escape(invoice.name)):
            self._statement("2026-05-01").action_complete()
        for amount, remove in ((120, "-KZ 077"), (45, "-KZ 076")):
            draft = self._invoice("2026-06-05", tax, amount, "in_invoice", post=False)
            original = draft.invoice_line_ids.tax_ids
            configured = original.copy({"name": f"Synthetic acquisition {amount}"})
            for line in configured.invoice_repartition_line_ids:
                line.tag_ids -= line.tag_ids.filtered(
                    lambda tag, remove=remove: tag.name == remove
                )
            draft.invoice_line_ids.tax_ids = configured
            draft.action_post()
        root = self._complete_xml(self._statement())
        self.assertEqual(root.findtext(".//KZ076"), "120.00")
        self.assertEqual(root.findtext(".//KZ077"), "45.00")

    def test_package_number_defaults_to_next(self):
        statement_model = self.env["l10n.at.tax.statement"]
        first, second, manual = statement_model.create(
            [
                {"company_id": self.company.id, "date_from": "2026-01-01"},
                {"company_id": self.company.id, "date_from": "2026-02-01"},
                {
                    "company_id": self.company.id,
                    "date_from": "2026-03-01",
                    "package_number": 1,
                },
            ]
        )
        self.assertEqual(first.package_number, 2)
        self.assertEqual(second.package_number, first.package_number + 1)
        self.assertEqual(manual.package_number, 1)
