# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import Command
from odoo.exceptions import ValidationError

from ..models.profit_loss import PROFIT_TYPES
from .common import MisAccountingCase


class TestProfitLoss(MisAccountingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["account.chart.template"].try_loading(
            "at", cls.company, install_demo=False
        )
        cls.chart_accounts = {
            account.code: account
            for account in cls.env["account.account"].search(
                [
                    ("company_ids", "=", cls.company.id),
                ]
            )
        }
        cls.journal = cls.env["account.journal"].create(
            {
                "company_id": cls.company.id,
                "name": "Profit and Loss Test",
                "code": "PLT",
                "type": "general",
            }
        )
        cls.offset = cls._account("PL00", "asset_current")

    def _post(self, balances, date="2025-06-15"):
        move_lines = [*balances, (self.offset, -sum(amount for _, amount in balances))]
        self.env["account.move"].create(
            {
                "company_id": self.company.id,
                "journal_id": self.journal.id,
                "date": date,
                "line_ids": [
                    Command.create(
                        {
                            "account_id": account.id,
                            "debit": max(amount, 0),
                            "credit": max(-amount, 0),
                        }
                    )
                    for account, amount in move_lines
                    if amount
                ],
            }
        ).action_post()

    def _report(self, name):
        return self._report_instance(
            f"l10n_at_mis_reports.mis_report_{name}",
            "2025-12-31",
            {"name": "2025", "type": "y", "offset": 0},
        )

    def _values(self, report):
        return {
            (row.kpi.name, row.account_id): next(row.iter_cells()).val or 0
            for row in report._compute_matrix().iter_rows()
        }

    def _profit_total(self):
        [(total,)] = self.env["account.move.line"]._read_group(
            [
                ("company_id", "=", self.company.id),
                ("parent_state", "=", "posted"),
                ("date", ">=", "2025-01-01"),
                ("date", "<=", "2025-12-31"),
                ("account_id.account_type", "in", PROFIT_TYPES),
            ],
            [],
            ["balance:sum"],
        )
        return -(total or 0)

    def test_gkv_classification_of_further_subpositions_and_appropriation(self):
        postings = {
            "bestand": ("4700", -11, "EBIT2"),
            "eigenleistungen": ("4710", -12, "EBIT3"),
            "rueckstellungsaufloesung": ("4720", -13, "EBIT4II"),
            "bezogene_leistungen": ("5810", 14, "EBIT5II"),
            "altersversorgung": ("6750", 15, None),
            "afa_umlauf": ("7090", 16, "EBIT7II"),
            "beteiligungsertraege_uebrige": ("8000", -17, "FIN10"),
            "beteiligungsertraege_verbundene": ("8010", -18, None),
            "wertpapierertraege_uebrige": ("8050", -19, "FIN11"),
            "wertpapierertraege_verbundene": ("8060", -20, None),
            "zinsertraege_uebrige": ("8100", -21, "FIN12"),
            "zinsertraege_verbundene": ("8110", -22, None),
            "finanzaufwendungen_uebrige": ("8220", 23, "FIN14"),
            "finanzabschreibungen": ("8240", 24, None),
            "finanzaufwendungen_verbundene": ("8250", 25, None),
            "zinsaufwendungen_uebrige": ("8300", 26, "FIN15"),
            "zinsaufwendungen_verbundene": ("8310", 27, None),
            "sonstige_steuern": ("7180", 28, "MTAX"),
            "aufloesung_kapitalruecklagen": ("9400", -30, "RCR"),
            "aufloesung_gewinnruecklagen": ("9410", -31, "RRR"),
            "zuweisung_gewinnruecklagen": ("9420", 32, "ARR"),
        }
        accounts = {}
        for position, (code, amount, core_tag) in postings.items():
            account = self.chart_accounts.get(code)
            if not account:
                kind = (
                    "equity"
                    if core_tag in ("RCR", "RRR", "ARR")
                    else "income_other"
                    if amount < 0
                    else "expense"
                )
                tag = (
                    f"l10n_at.account_tag_l10n_at_{core_tag}"
                    if core_tag
                    else f"l10n_at_mis_reports.ugb_profit_loss_tag_{position}"
                )
                account = self._account(code, kind, tag)
            accounts[code] = (account, amount)
        self._post(list(accounts.values()))
        gkv = self._values(self._report("ugb_profit_loss"))
        for position, (code, amount, _) in postings.items():
            self.assertEqual(gkv[position, None], -amount, position)
            self.assertEqual(gkv[position, accounts[code][0].id], -amount, position)
        self.assertEqual(gkv["kontrolle", None], 0)
        self.assertEqual(gkv["jahresueberschuss", None], self._profit_total())
        balance = self._values(self._report("ugb_balance"))
        self.assertEqual(gkv["bilanzgewinn", None], balance["PAIV", None])

    def test_explicit_tags_and_invalid_account_assignments(self):
        account = self.chart_accounts["4000"]
        self._post([(account, -47)])
        report = self._report("ugb_profit_loss")
        tag = self.env.ref(
            "l10n_at_mis_reports.ugb_profit_loss_tag_sonstige_ertraege_uebrige"
        )
        account.write({"tag_ids": [Command.link(tag.id)]})
        values = self._values(report)
        self.assertEqual(values["umsatz", None], 0)
        self.assertEqual(values["sonstige_ertraege_uebrige", account.id], 47)
        self.assertEqual(values["jahresueberschuss", None], 47)
        revenue_tag = self.env.ref("l10n_at_mis_reports.ugb_profit_loss_tag_umsatz")
        for test_account in (account, self.offset):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                test_account.write({"tag_ids": [Command.link(revenue_tag.id)]})

    def test_gkv_control_reports_accounts_even_when_saldos_cancel(self):
        extra_income = self._account("PL01", "income_other")
        extra_expense = self._account("PL02", "expense")
        self._post([(extra_income, -12), (extra_expense, 12)])
        gkv = self._values(self._report("ugb_profit_loss"))
        self.assertEqual(gkv["kontrolle", None], 24)
        self.assertEqual(gkv["kontrolle", extra_income.id], 12)
        self.assertEqual(gkv["kontrolle", extra_expense.id], 12)

    def test_untagged_ekr_operating_and_financial_accounts(self):
        cases = (
            ("4515", "income_other", -10, "bestand"),
            ("4585", "income_other", -11, "eigenleistungen"),
            ("4635", "income_other", -12, "anlageertraege"),
            ("4705", "income_other", -13, "rueckstellungsaufloesung"),
            ("4825", "income_other", -14, "sonstige_ertraege_uebrige"),
            ("49990", "income_other", -9, "sonstige_ertraege_uebrige"),
            ("8025", "income_other", -15, "beteiligungsertraege_uebrige"),
            ("8055", "income_other", -16, "wertpapierertraege_uebrige"),
            ("8125", "income_other", -17, "zinsertraege_uebrige"),
            ("8209", "income_other", -18, "finanzabgang_zuschreibung"),
            ("8235", "expense", 19, "finanzaufwendungen_uebrige"),
            ("8265", "expense_depreciation", 20, "finanzabschreibungen"),
            ("8285", "expense", 21, "zinsaufwendungen_uebrige"),
            ("8405", "income_other", -22, "sonstige_ertraege_uebrige"),
            ("8445", "expense", 23, "sonstige_aufwendungen_uebrige"),
            ("8915", "income_other", -24, "beteiligungsertraege_uebrige"),
            ("8925", "expense", 25, "finanzaufwendungen_uebrige"),
        )
        postings = [
            (self._account(code, kind), amount, position)
            for code, kind, amount, position in cases
        ]
        self._post([(account, amount) for account, amount, _ in postings])
        gkv = self._values(self._report("ugb_profit_loss"))
        for account, amount, position in postings:
            self.assertEqual(gkv[position, account.id], -amount, position)
        self.assertEqual(gkv["kontrolle", None], 0)
        self.assertEqual(gkv["finanzerfolg", None], 5)
        self.assertEqual(gkv["jahresueberschuss", None], self._profit_total())

    def test_appropriation_profit_accounts_do_not_change_annual_profit(self):
        reserve_accounts = (
            (self._account("8602", "income_other"), -10, "aufloesung_gewinnruecklagen"),
            (
                self._account("8712", "income_other"),
                -20,
                "aufloesung_kapitalruecklagen",
            ),
            (self._account("8762", "income_other"), -30, "aufloesung_gewinnruecklagen"),
            (self._account("8812", "income_other"), 40, "zuweisung_gewinnruecklagen"),
            (
                self._account(
                    "8332", "income_other", "l10n_at.account_tag_l10n_at_RRR"
                ),
                -8,
                "aufloesung_gewinnruecklagen",
            ),
            (
                self._account(
                    "8333",
                    "income_other",
                    "l10n_at_mis_reports.ugb_profit_loss_tag_zuweisung_gewinnruecklagen",
                ),
                3,
                "zuweisung_gewinnruecklagen",
            ),
        )
        self._post(
            [
                (self.chart_accounts["4000"], -100),
                *((account, amount) for account, amount, _ in reserve_accounts),
            ]
        )
        self._post([(self.chart_accounts["4000"], -45)], "2024-12-30")
        self._post([(self.chart_accounts["9390"], -12)])
        gkv = self._values(self._report("ugb_profit_loss"))
        for account, amount, position in reserve_accounts:
            self.assertEqual(gkv[position, account.id], -amount, position)
        self.assertEqual(gkv["kontrolle", None], 0)
        self.assertEqual(gkv["finanzerfolg", None], 0)
        self.assertEqual(gkv["jahresueberschuss", None], 100)
        self.assertEqual(self._profit_total(), 125)
        balance = self._values(self._report("ugb_balance"))
        self.assertEqual(balance["year_result", None], gkv["jahresueberschuss", None])
        self.assertEqual(gkv["gewinnvortrag", None], 57)
        self.assertEqual(gkv["bilanzgewinn", None], 182)
        self.assertEqual(balance["PAIV", None], gkv["bilanzgewinn", None])

    def test_deferred_tax_asset_from_austrian_chart(self):
        account = self.chart_accounts["2980"]
        self.assertIn(self.env.ref("l10n_at.account_tag_l10n_at_AC"), account.tag_ids)
        self._post([(account, 41)])
        balance = self._values(self._report("ugb_balance"))
        self.assertEqual(balance["AD", None], 41)
        self.assertEqual(balance["AC", None], 0)

    def test_parent_accounts_in_branch_balance_and_profit_loss(self):
        asset, revenue = self.chart_accounts["2500"], self.chart_accounts["4000"]
        branch = self._post_in_branch("2025-06-15", asset, revenue)
        self._post([(revenue, -19)])
        values = {}
        for name in ("ugb_balance", "ugb_profit_loss"):
            report = self._report(name)
            report.company_id = branch
            report = report.with_env(branch.env).with_context(lang="en_US")
            values[name] = self._values(report)
        self.assertEqual(values["ugb_balance"]["year_result", None], 321)
        self.assertEqual(values["ugb_profit_loss"]["jahresueberschuss", None], 321)
        self.assertEqual(values["ugb_profit_loss"]["umsatz", revenue.id], 321)
        detail = next(
            row
            for row in report._compute_matrix().iter_rows()
            if row.kpi.name == "umsatz" and row.account_id == revenue.id
        )
        action = report.drilldown(next(detail.iter_cells()).drilldown_arg)
        lines = report.env["account.move.line"].search(action["domain"])
        self.assertEqual(lines.company_id, branch)
