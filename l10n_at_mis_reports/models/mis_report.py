# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import _, fields, models
from odoo.exceptions import UserError

from .ugb_balance import UgbBalance


class MisReport(models.Model):
    _inherit = "mis.report"

    l10n_at_ugb_balance = fields.Boolean(string="UGB Balance Sheet")
    l10n_at_ugb_profit_loss = fields.Boolean(string="UGB Profit and Loss")

    def _prepare_aep(self, companies, currency=None):
        if self.l10n_at_ugb_profit_loss:
            companies = companies.with_context(l10n_at_ugb_hierarchical_accounts=True)
        return super()._prepare_aep(companies, currency)

    def _declare_and_compute_period(
        self,
        expression_evaluator,
        kpi_matrix,
        col_key,
        col_label,
        col_description,
        subkpis_filter=None,
        get_additional_query_filter=None,
        locals_dict=None,
        no_auto_expand_accounts=False,
    ):
        balance = None
        if (
            self.l10n_at_ugb_profit_loss
            and expression_evaluator.aep
            and expression_evaluator.aml_model in (None, "account.move.line")
        ):
            expression_evaluator.additional_move_line_filter = [
                *(expression_evaluator.additional_move_line_filter or []),
                ("company_id", "in", expression_evaluator.aep.companies.ids),
            ]
        if self.l10n_at_ugb_balance:
            aep = expression_evaluator.aep
            if len(aep.companies) != 1 or aep.companies not in self.env.companies:
                raise UserError(_("Select one active company for the balance sheet."))
            if aep.currency != aep.companies.currency_id:
                raise UserError(
                    _("The balance sheet is computed in the company currency.")
                )
            if expression_evaluator.aml_model not in (None, "account.move.line") or (
                expression_evaluator.additional_move_line_filter
                != [("parent_state", "=", "posted")]
            ):
                raise UserError(
                    _(
                        "Select posted actual entries without additional journal item "
                        "filters for the balance sheet."
                    )
                )
            balance = UgbBalance(
                aep.companies, fields.Date.to_date(expression_evaluator.date_to)
            ).compute()
            if locals_dict is None:
                locals_dict = {}
            locals_dict["balance_sheet"] = balance["amounts"]

        res = super()._declare_and_compute_period(
            expression_evaluator,
            kpi_matrix,
            col_key,
            col_label,
            col_description,
            subkpis_filter,
            get_additional_query_filter,
            locals_dict,
            no_auto_expand_accounts,
        )
        if balance and not no_auto_expand_accounts and not self.subkpi_ids:
            for kpi in self.kpi_ids.filtered("auto_expand_accounts"):
                for account_id, amount in balance["details"].get(kpi.name, {}).items():
                    value = aep.currency.round(amount)
                    if value:
                        kpi_matrix.set_values_detail_account(
                            kpi, col_key, account_id, [value], [None]
                        )
        return res


class MisReportInstance(models.Model):
    _inherit = "mis.report.instance"

    def drilldown(self, arg):
        self.ensure_one()
        if self.report_id.l10n_at_ugb_profit_loss:
            self = self.with_context(l10n_at_ugb_hierarchical_accounts=True)
        result = super().drilldown(arg)
        if (
            self.report_id.l10n_at_ugb_profit_loss
            and result
            and result.get("res_model") == "account.move.line"
        ):
            result["domain"].append(("company_id", "in", self.query_company_ids.ids))
        return result
