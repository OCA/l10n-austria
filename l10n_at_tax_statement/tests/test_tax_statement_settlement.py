# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from decimal import Decimal

from freezegun import freeze_time
from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import FinanzOnlineCase


@tagged("post_install", "-at_install")
@freeze_time("2026-11-29")
class TestVatSettlement(FinanzOnlineCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        accounts = cls.env["account.account"].with_company(cls.company)
        cls.clearing, cls.rounding = accounts.create(
            [
                {
                    "name": "Synthetic VAT payable",
                    "code": "299991",
                    "account_type": "liability_current",
                    "reconcile": True,
                    "company_ids": [Command.set(cls.company.ids)],
                },
                {
                    "name": "Synthetic VAT rounding",
                    "code": "699991",
                    "account_type": "expense",
                    "company_ids": [Command.set(cls.company.ids)],
                },
            ]
        )
        cls.journal = cls.chart.ref("general")
        cls.company.write(
            {
                "l10n_at_settlement_account_id": cls.clearing.id,
                "l10n_at_settlement_journal_id": cls.journal.id,
            }
        )

    def _settlement_balances(self, move):
        balances = {line.account_id.id: line.balance for line in move.line_ids}
        self.assertEqual(len(balances), len(move.line_ids))
        self.assertFalse(move.line_ids.tax_tag_ids)
        self.assertFalse(move.line_ids.tax_line_id)
        self.assertFalse(move.line_ids.tax_ids)
        return balances

    def test_settlement_clears_only_frozen_vat_lines(self):
        sale_tax = "sales_20_code022"
        output_account = self._account("3500")
        self._invoice("2026-06-04", sale_tax, 250)
        self._invoice("2026-06-05", "purchase_20_code060", 125, "in_invoice")
        reverse_charge = self._invoice(
            "2026-06-06", "purchase_rev_charge_19_2_25_5", 150, "in_invoice"
        )
        manual = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "date": "2026-06-08",
                    "journal_id": self.journal.id,
                    "line_ids": [
                        Command.create(
                            {
                                "account_id": output_account.id,
                                "credit": 7,
                                "tax_ids": [Command.clear()],
                            }
                        ),
                        Command.create(
                            {
                                "account_id": self._account("5010").id,
                                "debit": 7,
                                "tax_ids": [Command.clear()],
                            }
                        ),
                    ],
                }
            )
        )
        manual.action_post()
        statement = self._statement()
        self.assertFalse(statement.can_book_settlement)
        statement.action_complete()
        self.assertTrue(statement.can_book_settlement)
        self.assertFalse(statement.settlement_move_id)
        report = statement._get_tax_detail_report_data()
        self.assertEqual(report["settlement"]["booked"], 32)
        self.assertEqual(report["settlement"]["difference"], -7)
        control = statement.settlement_snapshot["tax_control"][str(output_account.id)]
        self.assertEqual(
            [Decimal(control[key]) for key in ("booked", "expected", "difference")],
            [-57, -50, -7],
        )
        self._invoice("2026-06-09", sale_tax, 100)
        action = statement.action_book_settlement()
        move = statement.settlement_move_id
        self.assertEqual(action["res_id"], move.id)
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.move_type, "entry")
        self.assertEqual(move.date, statement.date_to)
        self.assertEqual(move.journal_id, self.journal)
        self.assertIn("06/2026", move.ref)
        balances = self._settlement_balances(move)
        self.assertEqual(
            balances,
            {
                output_account.id: 50,
                self._account("2500").id: -25,
                self._account("2510").id: -30,
                self._account("3510").id: 30,
                self.clearing.id: -25,
            },
        )
        reverse_accounts = reverse_charge.line_ids.filtered("tax_line_id").account_id
        self.assertEqual(sum(balances[account.id] for account in reverse_accounts), 0)
        output_lines = self.env["account.move.line"].search(
            [
                ("company_id", "=", self.company.id),
                ("account_id", "=", output_account.id),
                ("parent_state", "=", "posted"),
            ]
        )
        self.assertEqual(sum(output_lines.mapped("balance")), -27)
        self.assertFalse(statement.can_book_settlement)

    def test_credit_is_booked_as_a_debit(self):
        self._invoice("2026-06-05", "purchase_20_code060", 150, "in_invoice")
        statement = self._statement()
        statement.action_complete()
        statement.action_book_settlement()
        self.assertEqual(
            self._settlement_balances(statement.settlement_move_id),
            {self._account("2500").id: -30, self.clearing.id: 30},
        )

    def test_report_explains_vat_payable_per_tax_code(self):
        self._invoice("2026-06-04", "sales_20_code022", 250)
        self._invoice("2026-06-05", "purchase_20_code060", 125, "in_invoice")
        self._invoice("2026-06-06", "purchase_rev_charge_19_2_25_5", 150, "in_invoice")
        statement = self._statement()
        statement.action_complete()
        report = statement._get_tax_detail_report_data()
        rows = {
            row["code"]: row
            for section in report["form"]["sections"]
            for row in section["rows"]
            if "code" in row
        }
        self.assertEqual((rows["022"]["base"], rows["022"]["tax"]), (250, 50))
        self.assertEqual(rows["060"]["tax"], 25)
        self.assertEqual(rows["000"]["base"], 250)
        settlement = report["settlement"]
        self.assertEqual(settlement["due"], 80)
        self.assertEqual(settlement["credit"], -55)
        self.assertEqual(settlement["declared"], Decimal("25.00"))
        html = self.env["ir.actions.report"]._render_qweb_html(
            "l10n_at_tax_statement.action_tax_statement_report", statement.ids
        )[0]
        amounts = etree.HTML(html).xpath(
            "//table[@class='esn-summary']//tr[td[1]='022']"
            "/td[@class='esn-amount']/text()"
        )
        self.assertEqual([amount.strip() for amount in amounts], ["250.00", "50.00"])

    def test_settlement_note_links_statement_and_keeps_detail_pdf(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        statement.action_complete()
        statement.action_book_settlement()
        move = statement.settlement_move_id
        note = move.message_ids.filtered("attachment_ids")
        self.assertEqual(len(note), 1)
        self.assertNotIn("not a draft", "".join(move.message_ids.mapped("body")))
        self.assertIn(f'data-oe-id="{statement.id}"', note.body)
        attachment = note.attachment_ids
        self.assertEqual(attachment.name, "ESN-U30-2026-06.pdf")
        self.assertEqual(
            (attachment.res_model, attachment.res_id), (move._name, move.id)
        )
        self.assertEqual(attachment.datas, statement.detail_file)
        statement.action_reopen()
        # The reversed entry keeps the document it was booked with.
        self.assertFalse(statement.detail_file)
        self.assertTrue(attachment.exists())

    def test_non_deductible_tax_stays_on_the_expense_account(self):
        bill = self._invoice(
            "2026-06-05", "purchase_20_code060", 100, "in_invoice", post=False
        )
        tax = bill.invoice_line_ids.tax_ids.copy(
            {"name": "Synthetic split purchase tax"}
        )
        distribution = []
        for line in tax.repartition_line_ids.filtered_domain(
            [("repartition_type", "=", "tax")]
        ):
            distribution.extend(
                [
                    Command.update(line.id, {"factor_percent": 50}),
                    Command.create(
                        {
                            "document_type": line.document_type,
                            "repartition_type": "tax",
                            "factor_percent": 50,
                            "account_id": self.rounding.id,
                        }
                    ),
                ]
            )
        tax.repartition_line_ids = distribution
        bill.invoice_line_ids.tax_ids = tax
        bill.action_post()
        expense_line = bill.line_ids.filtered_domain(
            [("account_id", "=", self.rounding.id)]
        )
        self.assertEqual(expense_line.balance, 10)
        self.assertTrue(expense_line.tax_line_id)
        self.assertFalse(expense_line.tax_tag_ids)
        statement = self._statement()
        statement.action_complete()
        statement.action_book_settlement()
        self.assertEqual(
            self._settlement_balances(statement.settlement_move_id),
            {self._account("2500").id: -10, self.clearing.id: 10},
        )

    def test_rounding_requires_an_account_and_is_booked(self):
        for day in ("2026-06-04", "2026-06-05"):
            self._invoice(day, "sales_20_code022", 0.03)
        statement = self._statement()
        statement.action_complete()
        amounts = statement._get_tax_detail_report_data()["settlement"]
        self.assertEqual(
            amounts,
            {
                "due": Decimal("0.01"),
                "credit": Decimal(0),
                "declared": Decimal("0.01"),
                "booked": Decimal("0.02"),
                "difference": Decimal("-0.01"),
            },
        )
        with self.assertRaisesRegex(UserError, r"rounding account.*0[.,]01"):
            statement.action_book_settlement()
        self.assertFalse(statement.settlement_move_id)
        self.company.l10n_at_settlement_rounding_account_id = self.rounding
        statement.action_book_settlement()
        self.assertEqual(
            self._settlement_balances(statement.settlement_move_id),
            {
                self._account("3500").id: 0.02,
                self.clearing.id: -0.01,
                self.rounding.id: -0.01,
            },
        )

    def test_large_difference_is_rejected_even_with_rounding_account(self):
        move = self._invoice("2026-06-05", "sales_20_code022", 100, post=False)
        tax = move.invoice_line_ids.tax_ids.copy(
            {"name": "Synthetic tax with incorrect U30 rate", "amount": 10}
        )
        move.invoice_line_ids.tax_ids = tax
        move.action_post()
        self.company.l10n_at_settlement_rounding_account_id = self.rounding
        statement = self._statement()
        statement.action_complete()
        with self.assertRaisesRegex(UserError, "exceeds the limit"):
            statement.action_book_settlement()
        self.assertFalse(statement.settlement_move_id)

    def test_no_duplicate_and_reopen_reverses_settlement(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        statement.action_complete()
        statement.action_book_settlement()
        original = statement.settlement_move_id
        with self.assertRaisesRegex(UserError, "already has a settlement entry"):
            statement.action_book_settlement()
        statement.action_reopen()
        self.assertFalse(statement.settlement_move_id)
        self.assertFalse(statement.settlement_snapshot)
        reversal = original.reversal_move_ids
        self.assertEqual(reversal.state, "posted")
        self.assertEqual(reversal.date, original.date)
        original_balances = self._settlement_balances(original)
        self.assertEqual(
            self._settlement_balances(reversal),
            {account: -balance for account, balance in original_balances.items()},
        )
        statement.action_complete()
        statement.action_book_settlement()
        self.assertNotEqual(statement.settlement_move_id, original)

    def test_period_lock_blocks_posting_or_reversal(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        self._invoice("2026-07-05", "sales_20_code022", 100)
        june = self._statement()
        july = self._statement("2026-07-01")
        june.action_complete()
        july.action_complete()
        june.action_book_settlement()
        original = june.settlement_move_id
        self.company.hard_lock_date = july.date_to
        with self.assertRaisesRegex(UserError, "Hard Lock Date"):
            june.action_reopen()
        self.assertEqual(june.state, "done")
        self.assertEqual(june.settlement_move_id, original)
        self.assertFalse(original.reversal_move_ids)
        with self.assertRaisesRegex(UserError, "Hard Lock Date"):
            july.action_book_settlement()
        self.assertFalse(july.settlement_move_id)

    def test_settlement_requires_configuration(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        statement.action_complete()
        self.company.write(
            {
                "l10n_at_settlement_account_id": False,
                "l10n_at_settlement_journal_id": False,
            }
        )
        self.assertFalse(statement.can_book_settlement)
        with self.assertRaisesRegex(UserError, "settlement account and journal"):
            statement.action_book_settlement()
