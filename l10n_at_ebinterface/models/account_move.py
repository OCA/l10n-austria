# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models

from .account_edi_xml_ebinterface import INVOICE_TAGS


class AccountMove(models.Model):
    _inherit = "account.move"

    l10n_at_ebi_xml_file = fields.Binary(
        string="ebInterface XML File",
        attachment=True,
        copy=False,
    )
    l10n_at_ebi_xml_id = fields.Many2one(
        comodel_name="ir.attachment",
        string="ebInterface Attachment",
        compute="_compute_l10n_at_ebi_xml_id",
        depends=["l10n_at_ebi_xml_file"],
    )

    def _compute_l10n_at_ebi_xml_id(self):
        self._compute_linked_attachment_id("l10n_at_ebi_xml_id", "l10n_at_ebi_xml_file")

    def _get_fields_to_detach(self):
        return [*super()._get_fields_to_detach(), "l10n_at_ebi_xml_file"]

    def _l10n_at_ebi_set_review(self, review):
        # The journal posts an uploaded bill right after the import, with the same
        # cursor. The precommit data would be lost with the next flush.
        marked = self.env.cr.cache.setdefault("l10n_at_ebi_review", set())
        if review:
            marked.update(self.ids)
            self.filtered(lambda move: move.auto_post != "no").auto_post = "no"
        else:
            marked.difference_update(self.ids)

    def _autopost_bill(self):
        if self.id in self.env.cr.cache.get("l10n_at_ebi_review", ()):
            return
        return super()._autopost_bill()

    def _get_edi_decoder(self, file_data, new=False):
        if file_data["type"] == "xml" and file_data["xml_tree"].tag in INVOICE_TAGS:
            return self.env["account.edi.xml.ebinterface"]._import_ebinterface_invoice
        return super()._get_edi_decoder(file_data, new=new)
