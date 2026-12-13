# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date

from freezegun import freeze_time

from odoo import Command
from odoo.tests import tagged

from ..models.tax_statement_review import postpone_deadline
from .common import FinanzOnlineCase


@tagged("post_install", "-at_install")
@freeze_time("2026-11-29")
class TestVatStatementReview(FinanzOnlineCase):
    def test_due_date_postponed_under_bao(self):
        for date_from, period, due in [
            ("2026-10-01", "month", "2026-12-15"),
            ("2026-09-01", "month", "2026-11-16"),
            ("2026-07-01", "quarter", "2026-11-16"),
        ]:
            with self.subTest(date_from=date_from, period=period):
                statement = self._statement(date_from, period=period)
                self.assertEqual(statement.due_date, date.fromisoformat(due))
        for deadline, last_day in [
            ("2027-03-26", "2027-03-30"),
            ("2026-12-24", "2026-12-28"),
            ("2026-06-04", "2026-06-05"),
            ("2026-12-15", "2026-12-15"),
        ]:
            with self.subTest(deadline=deadline):
                self.assertEqual(
                    postpone_deadline(date.fromisoformat(deadline)),
                    date.fromisoformat(last_day),
                )

    def test_review_hints(self):
        day = "2026-06-05"
        self._invoice(day, "sales_20_code022", 100)
        draft = self._invoice(day, "sales_20_code022", 50, post=False)
        untagged = self._invoice(day, "sales_20_code022", 70)
        untagged.button_draft()
        untagged.invoice_line_ids.tax_ids = False
        untagged.action_post()
        cents = self._invoice(day, "sales_20_code022", 0.5)
        cents.button_draft()
        cents.invoice_line_ids.tax_ids = False
        cents.action_post()
        supply = self._invoice(day, "sales_eu_0_code017", 300)
        statement = self._statement()
        self.assertEqual(statement.draft_move_count, 1)
        action = statement.action_view_draft_moves()
        self.assertEqual(self.env["account.move"].search(action["domain"]), draft)
        self.assertEqual(statement.untagged_income_count, 1)
        self.assertEqual(statement.untagged_income_amount, 70)
        action = statement.action_view_untagged_income()
        self.assertEqual(
            self.env["account.move.line"].search(action["domain"]),
            untagged.invoice_line_ids,
        )
        self.assertFalse(statement.has_ec_sales_list_difference)
        self.assertEqual(statement.ec_supply_amount, 300)
        self.assertEqual(statement.ec_sales_list_amount, 300)
        self.assertTrue(supply.invoice_line_ids.tax_tag_ids)

        tax = self.chart.ref("account_tax_template_sales_eu_0_code017")
        without_zm = tax.copy({"name": "Synthetic supply without ZM tag"})
        for line in without_zm.invoice_repartition_line_ids:
            line.tag_ids = line.tag_ids.filtered(lambda tag: "AT_ZM" not in tag.name)
        other = self._invoice(day, "sales_eu_0_code017", 40, post=False)
        other.invoice_line_ids.tax_ids = [Command.set(without_zm.ids)]
        other.action_post()
        statement.invalidate_recordset()
        self.assertEqual(statement.draft_move_count, 1)
        self.assertTrue(statement.has_ec_sales_list_difference)
        self.assertEqual(statement.ec_supply_amount, 340)
        self.assertEqual(statement.ec_sales_list_amount, 300)
        action = statement.action_view_ec_supply_difference()
        self.assertEqual(
            self.env["account.move.line"].search(action["domain"]),
            other.invoice_line_ids,
        )

        draft.button_cancel()
        statement.action_complete()
        self.assertEqual(statement.draft_move_count, 0)
        self.assertFalse(statement.has_ec_sales_list_difference)
