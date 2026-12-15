# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from freezegun import freeze_time

from odoo.tests import tagged

from .common import FinanzOnlineCase


@tagged("post_install", "-at_install")
@freeze_time("2026-11-29")
class TestVatStatementForm(FinanzOnlineCase):
    def _rows(self, form):
        rows = {}
        for section in form["sections"]:
            for row in section["rows"]:
                rows[row.get("code") or row["label"]] = row
        return rows

    def test_form_sections_amounts_and_print(self):
        day = "2026-06-05"
        self._invoice(day, "sales_20_code022", 100)
        self._invoice(day, "sales_eu_0_code017", 300)
        self._invoice(day, "purchase_20_code060", 50, "in_invoice")
        self._invoice(day, "purchase_eu_20", 200, "in_invoice")
        statement = self._statement(exemption_code="7")
        form = statement._get_u30_form_data()
        self.assertEqual(
            [section["title"] for section in form["sections"]],
            [
                "Supplies, services and own consumption",
                "Intra-Community acquisitions",
                "Input VAT",
                "Other adjustments",
            ],
        )
        rows = self._rows(form)
        self.assertNotIn("124", rows)
        self.assertNotIn("125", rows)
        self.assertEqual(rows["000"]["base"], 400)
        self.assertEqual((rows["022"]["base"], rows["022"]["tax"]), (100, 20))
        self.assertEqual(rows["017"]["base"], 300)
        self.assertIsNone(rows["011"]["base"])
        self.assertIn("VST 7", rows["020"]["label"])
        self.assertEqual(rows["Total"]["base"], 400)
        total_taxable = "Total taxable supplies, services and own consumption"
        self.assertEqual(rows[total_taxable]["base"], 100)
        self.assertEqual((rows["072"]["base"], rows["072"]["tax"]), (200, 40))
        self.assertEqual(rows["065"]["tax"], 40)
        self.assertEqual(rows["060"]["tax"], 10)
        self.assertEqual(rows["Total deductible input VAT"]["tax"], 50)
        self.assertEqual(form["payable"], 10)

        action = statement.action_print_u30_form()
        self.assertEqual(action["type"], "ir.actions.report")
        self.assertEqual(statement._u30_form_filename(), "U30-2026-06")
        html = (
            self.env["ir.actions.report"]
            ._render_qweb_html(
                "l10n_at_tax_statement.action_tax_statement_form_report", statement.ids
            )[0]
            .decode()
        )
        self.assertIn("Intra-Community acquisitions", html)
        self.assertIn("Draft:", html)

        statement.exemption_code = False
        statement.action_complete()
        self._invoice(day, "sales_20_code022", 30)
        completed = statement._get_u30_form_data()
        self.assertEqual(self._rows(completed)["000"]["base"], 400)
        self.assertEqual(completed["payable"], 10)
        quarter = self._statement("2026-07-01", period="quarter")
        self.assertIn("124", self._rows(quarter._get_u30_form_data()))
        self.assertEqual(quarter._u30_form_filename(), "U30-2026-Q3")
