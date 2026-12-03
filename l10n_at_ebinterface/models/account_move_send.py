# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, models

from .res_partner import EBINTERFACE_FORMAT


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    def _get_ebinterface_builder(self, move, invoice_edi_format):
        if invoice_edi_format == EBINTERFACE_FORMAT and move.move_type in (
            "out_invoice",
            "out_refund",
        ):
            return move.commercial_partner_id._get_edi_builder(invoice_edi_format)

    def _get_alerts(self, moves, moves_data):
        alerts = super()._get_alerts(moves, moves_data)
        for move in moves:
            builder = self._get_ebinterface_builder(
                move, moves_data[move]["invoice_edi_format"]
            )
            if builder is None or move.l10n_at_ebi_xml_id:
                continue
            if errors := builder._check_ebinterface_export(move):
                alerts[f"l10n_at_ebi_{move.id}"] = {
                    "level": "danger",
                    "message": "\n".join([move.display_name, *errors]),
                }
        return alerts

    def _get_invoice_extra_attachments(self, move):
        attachments = super()._get_invoice_extra_attachments(move)
        return attachments | move.l10n_at_ebi_xml_id

    @api.model
    def _get_mail_params(self, move, move_data):
        params = super()._get_mail_params(move, move_data)
        xml = move.l10n_at_ebi_xml_id
        # Only with ebInterface as format of this sending.
        if (
            xml
            and self._get_ebinterface_builder(move, move_data.get("invoice_edi_format"))
            is None
        ):
            params["attachments"] = [
                item for item in params["attachments"] if item != (xml.name, xml.raw)
            ]
        return params

    def _get_placeholder_mail_attachments_data(
        self, move, invoice_edi_format=None, extra_edis=None
    ):
        attachments = super()._get_placeholder_mail_attachments_data(
            move, invoice_edi_format=invoice_edi_format, extra_edis=extra_edis
        )
        builder = self._get_ebinterface_builder(move, invoice_edi_format)
        if builder is not None and not move.l10n_at_ebi_xml_id:
            filename = builder._export_invoice_filename(move)
            attachments.append(
                {
                    "id": f"placeholder_{filename}",
                    "name": filename,
                    "mimetype": "application/xml",
                    "placeholder": True,
                }
            )
        return attachments

    def _hook_invoice_document_before_pdf_report_render(self, invoice, invoice_data):
        super()._hook_invoice_document_before_pdf_report_render(invoice, invoice_data)
        builder = self._get_ebinterface_builder(
            invoice, invoice_data["invoice_edi_format"]
        )
        if builder is None or invoice.l10n_at_ebi_xml_id or invoice_data.get("error"):
            return

        xml, errors = builder._export_invoice(invoice)
        if errors:
            invoice_data["error"] = {
                "error_title": self.env._("Could not generate the ebInterface XML."),
                "errors": errors,
            }
        else:
            invoice_data["l10n_at_ebi_attachment_vals"] = {
                "name": builder._export_invoice_filename(invoice),
                "raw": xml,
                "mimetype": "application/xml",
                "res_model": invoice._name,
                "res_id": invoice.id,
                "res_field": "l10n_at_ebi_xml_file",
            }

    def _link_invoice_documents(self, invoices_data):
        result = super()._link_invoice_documents(invoices_data)
        values = [
            data["l10n_at_ebi_attachment_vals"]
            for data in invoices_data.values()
            if "l10n_at_ebi_attachment_vals" in data
        ]
        if values:
            attachments = self.env["ir.attachment"].sudo().create(values)
            moves = self.env["account.move"].browse(attachments.mapped("res_id"))
            moves.invalidate_recordset(["l10n_at_ebi_xml_id", "l10n_at_ebi_xml_file"])
        return result
