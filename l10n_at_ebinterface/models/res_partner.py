# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models

EBINTERFACE_FORMAT = "ebinterface_6p1"


class ResPartner(models.Model):
    _inherit = "res.partner"

    invoice_edi_format = fields.Selection(
        selection_add=[(EBINTERFACE_FORMAT, "ebInterface 6.1 (Austria)")],
    )

    @api.model
    def _get_edi_builder(self, invoice_edi_format):
        if invoice_edi_format == EBINTERFACE_FORMAT:
            return self.env["account.edi.xml.ebinterface"]
        return super()._get_edi_builder(invoice_edi_format)
