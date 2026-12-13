# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_at_fastnr = fields.Char(string="FinanzOnline Tax Number")
    l10n_at_submitter_fastnr = fields.Char(string="FinanzOnline Submitter Tax Number")
    l10n_at_customer_info = fields.Char(string="FinanzOnline Customer Reference")
    l10n_at_settlement_account_id = fields.Many2one(
        "account.account",
        string="VAT Settlement Account",
        check_company=True,
        domain="[('deprecated', '=', False), "
        "('internal_group', 'in', ('asset', 'liability', 'equity'))]",
    )
    l10n_at_settlement_journal_id = fields.Many2one(
        "account.journal",
        string="VAT Settlement Journal",
        check_company=True,
        domain="[('type', '=', 'general')]",
    )
    l10n_at_settlement_rounding_account_id = fields.Many2one(
        "account.account",
        string="VAT Rounding Account",
        check_company=True,
        domain="[('deprecated', '=', False), ('account_type', '!=', 'off_balance')]",
    )

    @api.constrains("l10n_at_settlement_account_id", "l10n_at_settlement_journal_id")
    def _check_l10n_at_settlement_configuration(self):
        for company in self:
            group = company.l10n_at_settlement_account_id.internal_group
            if group and group not in ("asset", "liability", "equity"):
                raise ValidationError(
                    self.env._("Select a balance sheet account for VAT settlement.")
                )
            journal = company.l10n_at_settlement_journal_id
            if journal and (journal.type != "general" or journal.company_id != company):
                raise ValidationError(
                    self.env._("Select a miscellaneous journal for this company.")
                )

    @api.constrains("l10n_at_fastnr", "l10n_at_submitter_fastnr")
    def _check_l10n_at_fastnr(self):
        for company in self:
            for number in (company.l10n_at_fastnr, company.l10n_at_submitter_fastnr):
                if number and not (
                    re.fullmatch("[0-9]{9}", number)
                    and 10000010 <= int(number) <= 989999999
                ):
                    raise ValidationError(
                        self.env._("Enter a valid nine-digit FinanzOnline tax number.")
                    )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_at_fastnr = fields.Char(related="company_id.l10n_at_fastnr", readonly=False)
    l10n_at_submitter_fastnr = fields.Char(
        related="company_id.l10n_at_submitter_fastnr", readonly=False
    )
    l10n_at_customer_info = fields.Char(
        related="company_id.l10n_at_customer_info", readonly=False
    )
    l10n_at_settlement_account_id = fields.Many2one(
        related="company_id.l10n_at_settlement_account_id",
        readonly=False,
        check_company=True,
    )
    l10n_at_settlement_journal_id = fields.Many2one(
        related="company_id.l10n_at_settlement_journal_id",
        readonly=False,
        check_company=True,
    )
    l10n_at_settlement_rounding_account_id = fields.Many2one(
        related="company_id.l10n_at_settlement_rounding_account_id",
        readonly=False,
        check_company=True,
    )
