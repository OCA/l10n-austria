# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged


# Creating a test company may require fields added by other installed modules.
@tagged("post_install", "-at_install")
class MisAccountingCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # MIS formats dates in the user language.
        cls.env["res.lang"]._activate_lang("en_US")
        company = cls.env["res.company"].create(
            {
                "name": f"MIS Test {cls.__name__}",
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

    @classmethod
    def _account(cls, code, account_type, *tag_xmlids, name=None):
        return cls.env["account.account"].create(
            {
                "name": name or code,
                "code": code,
                "account_type": account_type,
                "company_ids": [Command.set(cls.company.ids)],
                "tag_ids": [
                    Command.link(cls.env.ref(xmlid).id) for xmlid in tag_xmlids
                ],
                "reconcile": account_type in ("liability_payable", "asset_receivable"),
            }
        )

    def _report_instance(self, report_xmlid, pivot_date, *periods):
        report = self.env.ref(report_xmlid)
        instance = self.env["mis.report.instance"].create(
            {
                "name": report.name,
                "report_id": report.id,
                "company_id": self.company.id,
                "currency_id": self.company.currency_id.id,
                "target_move": "posted",
                "date": pivot_date,
                "display_columns_description": True,
                "period_ids": [
                    Command.create({"mode": "relative", **period}) for period in periods
                ],
            }
        )
        self.assertEqual(instance.query_company_ids, self.company)
        return instance.with_context(lang="en_US")

    def _reader(self, purpose, companies=None):
        return new_test_user(
            self.env,
            login=f"mis_test_{purpose}_{self.company.id}",
            groups="account.group_account_readonly",
            context={"no_reset_password": True},
            company_id=self.company.id,
            company_ids=[Command.set((companies or self.company).ids)],
            lang="en_US",
        )

    def _post_in_branch(self, date, debit_account, credit_account):
        # A branch can post to the same accounts as its parent company.
        branch = self.env["res.company"].create(
            {
                "name": f"{self.company.name} Branch",
                "parent_id": self.company.id,
                "country_id": self.company.country_id.id,
                "currency_id": self.company.currency_id.id,
            }
        )
        branch = branch.with_context(allowed_company_ids=[branch.id, self.company.id])
        journal = branch.env["account.journal"].create(
            {
                "name": "Branch Test",
                "code": "BRT",
                "type": "general",
                "company_id": branch.id,
            }
        )
        branch.env["account.move"].create(
            {
                "company_id": branch.id,
                "journal_id": journal.id,
                "date": date,
                "line_ids": [
                    Command.create({"account_id": debit_account.id, "debit": 321}),
                    Command.create({"account_id": credit_account.id, "credit": 321}),
                ],
            }
        ).action_post()
        return branch
