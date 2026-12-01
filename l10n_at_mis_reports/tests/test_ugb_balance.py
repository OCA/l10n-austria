# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from datetime import date

from odoo import Command
from odoo.tools import format_date

from ..models.ugb_balance import UgbBalance
from .common import MisAccountingCase


class TestUgbBalance(MisAccountingCase):
    def test_statement_date_equity_and_partner_balances(self):
        specs = {
            "bank": ("280097", "asset_cash"),
            "capital": ("910097", "equity"),
            "trade_receivable": ("200097", "asset_receivable"),
            "trade_payable": ("330097", "liability_payable"),
            "tax": ("353197", "liability_current"),
            "revenue": ("400097", "income"),
            "expense": ("700097", "expense"),
            "opening_clearing": ("9990", "equity"),
        }
        accounts = {
            key: self._account(code, kind, name=key)
            for key, (code, kind) in specs.items()
        }
        partners = self.env["res.partner"].create(
            [
                {"name": name, "company_id": self.company.id}
                for name in ("UGB A", "UGB B")
            ]
        )
        journal = self.env["account.journal"].create(
            {
                "name": "Balance Sheet Test",
                "code": "UGBT",
                "type": "general",
                "company_id": self.company.id,
            }
        )

        def entry(date, *legs, post=True):
            move = self.env["account.move"].create(
                {
                    "date": date,
                    "journal_id": journal.id,
                    "line_ids": [
                        Command.create(
                            {
                                "account_id": accounts[key].id,
                                "partner_id": partners[i].id,
                                "debit": max(amount, 0),
                                "credit": max(-amount, 0),
                            }
                        )
                        for key, amount, i in legs
                    ],
                }
            )
            if post:
                move.action_post()

        entry("2023-01-04", ("bank", 1000, 0), ("capital", -1000, 0))
        entry("2023-12-13", ("bank", 70, 0), ("revenue", -70, 0))
        entry("2024-04-03", ("bank", 60, 0), ("revenue", -60, 0))
        entry("2024-04-03", ("trade_receivable", 100, 0), ("revenue", -100, 0))
        entry("2024-04-04", ("bank", 40, 1), ("trade_receivable", -40, 1))
        entry("2024-04-04", ("expense", 25, 0), ("trade_payable", -25, 0))
        entry("2024-04-05", ("trade_payable", 10, 1), ("bank", -10, 1))
        entry("2024-04-06", ("tax", 30, 0), ("bank", -30, 0))
        entry("2024-04-07", ("bank", 50, 0), ("opening_clearing", -50, 0))
        entry("2024-04-07", ("bank", 900, 1), ("revenue", -900, 1), post=False)
        entry("2024-05-01", ("bank", 800, 1), ("revenue", -800, 1))

        branch = self._post_in_branch(
            "2024-04-07", accounts["bank"], accounts["revenue"]
        )
        reader = self._reader("ugb_balance", self.company | branch)
        report = self._report_instance(
            "l10n_at_mis_reports.mis_report_ugb_balance",
            "2024-04-30",
            {"name": "Reporting Date", "type": "d", "offset": 0, "sequence": 10},
            {"name": "Prior Year End", "type": "y", "offset": -1, "sequence": 20},
        )
        report = report.with_user(reader).with_context(
            allowed_company_ids=[branch.id, self.company.id],
        )
        matrix = report._compute_matrix()
        rows = [row for row in matrix.iter_rows() if not row.account_id]
        names = [row.kpi.name for row in rows]
        self.assertLess(names.index("assets_total"), names.index("liabilities_heading"))
        values = {row.kpi.name: [cell.val for cell in row.iter_cells()] for row in rows}
        self.assertEqual(values["assets_total"], [1320, 1070])
        self.assertEqual(values["liabilities_total"], [1270, 1070])
        self.assertEqual(values["ledger_difference"], [0, 0])
        self.assertEqual(values["year_result"], [135, 70])
        self.assertEqual(values["profit_forward"][0], 70)
        self.assertEqual(values["unassigned_credit"][0], 50)
        self.assertEqual(values["ABII1"][0], 100)
        self.assertEqual(values["ABII4"][0], 40)
        self.assertEqual(values["PCIV"][0], 25)
        self.assertEqual(values["PCVIII3"][0], 40)

        html, render_type = report.env["ir.actions.report"]._render_qweb_html(
            "mis_builder.report_mis_report_instance",
            report.ids,
        )
        self.assertEqual(render_type, "html")
        self.assertLess(
            html.index(b"Total assets"), html.index(b"Total equity and liabilities")
        )
        statement_date = format_date(report.env, date(2024, 4, 30))
        self.assertIn(statement_date.encode(), html)

    def test_equity_reserves_follow_ugb_without_code_exceptions(self):
        expected = {
            "9200": "PAII1",
            "9240": "PAII2",
            "9300": "PAIII1",
            "9330": "PAIII2",
            "9340": "PAIII3",
            "9380": "PAIV",
        }
        self.assertEqual(
            {code: UgbBalance._equity_section(code) for code in expected}, expected
        )
        tags = UgbBalance(self.company, date(2026, 12, 31))._balance_tags()
        # Codes from the standard chart follow the general rules unless tagged.
        cases = {
            ("095097", "asset_fixed"): "AAIII5",
            ("225097", "asset_current"): "ABII4",
            ("290097", "asset_prepayments"): "AC",
            ("933097", "off_balance"): "unassigned",
        }
        for (code, kind), section in cases.items():
            account = self._account(code, kind, name=f"Reserve test {code}")
            self.assertEqual(UgbBalance._section(account, tags), section, code)
        tagged = self._account(
            "933197", "equity", "l10n_at.account_tag_l10n_at_PAIII3", name="Tagged"
        )
        self.assertEqual(UgbBalance._section(tagged, tags), "PAIII3")
