# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from base64 import b64decode

from lxml import etree

from odoo import Command
from odoo.tests import TransactionCase
from odoo.tools import file_open


class FinanzOnlineCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create(
            {
                "name": "Synthetic VAT Test Company",
                "country_id": cls.env.ref("base.at").id,
                "currency_id": cls.env.ref("base.EUR").id,
                "l10n_at_fastnr": "010000010",
            }
        )
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.chart.try_loading("at", cls.company, install_demo=False)
        cls.statements = cls.env["l10n.at.tax.statement"].with_company(cls.company)
        cls.partner = cls.env["res.partner"].create({"name": "Synthetic VAT Partner"})

    def _statement(self, date_from="2026-06-01", **values):
        return self.statements.create(
            {"date_from": date_from, "package_number": 1, **values}
        )

    def _account(self, code):
        return self.chart.ref(f"chart_at_template_{code}")

    def _invoice(
        self,
        date,
        tax,
        amount,
        move_type="out_invoice",
        partner=None,
        post=True,
        *,
        extra_lines=(),
        ref=None,
    ):
        code = "5010" if move_type.startswith("in") else "4000"
        invoice_lines = []
        for tax_code, price, account_code in [(tax, amount, code), *extra_lines]:
            account = self._account(account_code)
            line_tax = self.chart.ref(f"account_tax_template_{tax_code}")
            invoice_lines.append(
                Command.create(
                    {
                        "name": "Synthetic transaction",
                        "account_id": account.id,
                        "price_unit": price,
                        "tax_ids": [Command.set(line_tax.ids)],
                    }
                )
            )
        move = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": move_type,
                    "partner_id": (partner or self.partner).id,
                    "invoice_date": date,
                    "date": date,
                    "ref": ref,
                    "invoice_line_ids": invoice_lines,
                }
            )
        )
        if post:
            move.action_post()
        return move

    def _complete_xml(self, statement):
        statement.action_complete()
        root = etree.fromstring(b64decode(statement.xml_file))
        with file_open(statement._xml_format()[2], "rb") as schema:
            etree.XMLSchema(etree.parse(schema)).assertValid(root)
        return root
