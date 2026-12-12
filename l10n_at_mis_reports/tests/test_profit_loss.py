# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestProfitLoss(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("en_US")
        company = cls.env["res.company"].create(
            {
                "name": "MIS Profit and Loss Test",
                "country_id": cls.env.ref("base.at").id,
                "currency_id": cls.env.ref("base.EUR").id,
                "fiscalyear_last_month": "12",
                "fiscalyear_last_day": 31,
            }
        )
        cls.env = cls.env(
            context={**cls.env.context, "allowed_company_ids": company.ids}
        )
        cls.company = company.with_env(cls.env)
        cls.env["account.chart.template"].try_loading(
            "at", cls.company, install_demo=False
        )
        cls.chart_accounts = {
            account.code: account
            for account in cls.env["account.account"].search(
                [
                    ("company_ids", "=", cls.company.id),
                    ("code", "in", ("4000", "5000", "6200")),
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

    @classmethod
    def _account(cls, code, account_type, *tag_xmlids):
        return cls.env["account.account"].create(
            {
                "name": code,
                "code": code,
                "account_type": account_type,
                "company_ids": [Command.set(cls.company.ids)],
                "tag_ids": [Command.link(cls.env.ref(tag).id) for tag in tag_xmlids],
            }
        )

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

    def _values(self):
        template = self.env.ref("l10n_at_mis_reports.mis_report_ugb_profit_loss")
        report = (
            self.env["mis.report.instance"]
            .with_context(lang="en_US")
            .create(
                {
                    "name": template.name,
                    "report_id": template.id,
                    "company_id": self.company.id,
                    "target_move": "posted",
                    "date": "2025-12-31",
                    "period_ids": [
                        Command.create(
                            {
                                "name": "2025",
                                "mode": "relative",
                                "type": "y",
                                "offset": 0,
                            }
                        )
                    ],
                }
            )
        )
        return {
            (row.kpi.name, row.account_id): next(row.iter_cells()).val or 0
            for row in report._compute_matrix().iter_rows()
        }

    def test_chart_tags_and_annual_profit(self):
        revenue = self.chart_accounts["4000"]
        self._post([(revenue, -100), (self.chart_accounts["5000"], 30)])
        values = self._values()
        self.assertEqual(values["umsatz", revenue.id], 100)
        self.assertEqual(values["material_gesamt", None], -30)
        self.assertEqual(values["jahresueberschuss", None], 70)
        self.assertEqual(values["kontrolle", None], 0)

    def test_replace_chart_tag(self):
        salaries = self.chart_accounts["6200"]
        chart_tag = self.env.ref("l10n_at.account_tag_l10n_at_EBIT6I")
        ugb_tag = self.env.ref("l10n_at_mis_reports.ugb_profit_loss_tag_gehaelter")
        salaries.tag_ids = [Command.unlink(chart_tag.id), Command.link(ugb_tag.id)]
        self._post([(salaries, 40)])
        values = self._values()
        self.assertEqual(values["gehaelter", salaries.id], -40)
        self.assertEqual(values["loehne_gehaelter", None], -40)
        self.assertEqual(values["personal", None], -40)

    def test_control_expands_accounts_without_position_tags(self):
        income = self._account("410099", "income", "account.account_tag_operating")
        expense = self._account("PL01", "expense")
        self._post([(income, -12), (expense, 12)])
        values = self._values()
        self.assertEqual(values["kontrolle", None], 24)
        self.assertEqual(values["kontrolle", income.id], 12)
        self.assertEqual(values["kontrolle", expense.id], 12)
        self.assertEqual(values["umsatz", None], 0)

    def test_booked_carryforward_and_reserve_release(self):
        carryforward = self._account(
            "PL02", "equity", "l10n_at_mis_reports.ugb_profit_loss_tag_gewinnvortrag"
        )
        release = self._account("PL03", "equity", "l10n_at.account_tag_l10n_at_RRR")
        self._post([(carryforward, -25)], "2024-12-30")
        self._post([(self.chart_accounts["4000"], -100), (release, -10)])
        values = self._values()
        self.assertEqual(values["gewinnvortrag", None], 25)
        self.assertEqual(values["aufloesung_gewinnruecklagen", release.id], 10)
        self.assertEqual(values["jahresueberschuss", None], 100)
        self.assertEqual(values["bilanzgewinn", None], 135)
