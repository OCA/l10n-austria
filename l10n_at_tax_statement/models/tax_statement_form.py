# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from decimal import Decimal

from odoo import models
from odoo.exceptions import UserError

from .tax_statement import (
    ACQUISITIONS,
    EXEMPT,
    INPUT_CREDITS,
    NEW_SCHEMA,
    SALES,
    TAX_DUE,
    round_amount,
)

FORM_REPORT = "l10n_at_tax_statement.action_tax_statement_form_report"
NEW_RATE_NUMBERS = {"124", "125"}


class TaxStatement(models.Model):
    # Keep the U30 print layout separate from statement review.
    # pylint: disable-next=consider-merging-classes-inherited
    _inherit = "l10n.at.tax.statement"

    def _get_u30_form_amounts(self):
        if self.state == "done":
            return {
                line.code[2:]: round_amount(line.amount, "0.01")
                for line in self.line_ids
            }
        return {
            line["code"][2:]: line["amount"] for line in self._get_statement_lines()
        }

    def _get_u30_form_data(self, amounts=None, *, compact=False):
        """Return the U30 sections with optional filtering for the detail report."""
        self.ensure_one()
        self.check_access("read")
        if self.kind != "u30":
            raise UserError(self.env._("Only VAT statements have a U30 form."))
        _ = self.env._
        if amounts is None:
            amounts = self._get_u30_form_amounts()
        effects = self._get_settlement_effects(amounts)
        labels = self._get_u30_code_labels()
        new_rates = self.date_from >= NEW_SCHEMA

        def total(numbers):
            zero = Decimal(0)
            return sum((amounts.get(n, zero) for n in numbers.split()), zero)

        def lines(numbers, column="base"):
            rows = []
            for number in numbers.split():
                if number in NEW_RATE_NUMBERS and not new_rates:
                    continue
                amount = amounts.get(number)
                if compact and number != "000" and not amount:
                    continue
                label = labels[number]
                if number == "020" and self.exemption_code:
                    label = _(
                        "%(label)s (VST %(code)s)",
                        label=label,
                        code=self.exemption_code,
                    )
                row = {"type": "line", "code": number, "label": label}
                if column == "base":
                    row["base"] = amount
                    if number in effects and effects[number][0]:
                        row["tax"] = effects[number][1]
                else:
                    row["tax"] = amount
                rows.append(row)
            return rows

        def group(label, rows):
            return [{"type": "heading", "label": label}, *rows] if rows else []

        def subtotal(label, rows, base=None, tax=None):
            if compact and not (
                base or tax or any(row.get("base") or row.get("tax") for row in rows)
            ):
                return []
            return [{"type": "subtotal", "label": label, "base": base, "tax": tax}]

        taxable = total("000 001") - total("021")
        deductible = total(f"{INPUT_CREDITS} 063 067") - total("062")
        payable = sum((effect for _rate, effect in effects.values()), Decimal(0))
        supplies = lines("000 001 021")
        sales = lines(SALES)
        acquisitions = lines("070 071")
        acquisition_rates = lines(ACQUISITIONS)
        input_vat = lines(f"{INPUT_CREDITS} 062 063 067", column="tax")
        sections = [
            {
                "title": _("Supplies, services and own consumption"),
                "rows": [
                    *supplies,
                    *subtotal(_("Total"), supplies, base=taxable),
                    *group(
                        _("Of which tax-exempt with input tax deduction"),
                        lines("011 012 015 017 018"),
                    ),
                    *group(
                        _("Of which tax-exempt without input tax deduction"),
                        lines("019 016 020"),
                    ),
                    *subtotal(
                        _("Total taxable supplies, services and own consumption"),
                        sales,
                        base=taxable - total(EXEMPT),
                    ),
                    *group(_("Of which taxable at"), sales),
                    *group(_("VAT due"), lines(f"056 {TAX_DUE}", column="tax")),
                ],
            },
            {
                "title": _("Intra-Community acquisitions"),
                "rows": [
                    *acquisitions,
                    *subtotal(
                        _("Total taxable intra-Community acquisitions"),
                        acquisitions + acquisition_rates,
                        base=total("070") - total("071"),
                    ),
                    *group(_("Of which taxable at"), acquisition_rates),
                    *group(_("Acquisitions not to be taxed"), lines("076 077")),
                ],
            },
            {
                "title": _("Input VAT"),
                "rows": [
                    *input_vat,
                    *subtotal(
                        _("Total deductible input VAT"), input_vat, tax=deductible
                    ),
                ],
            },
            {
                "title": _("Other adjustments"),
                "rows": lines("090", column="tax"),
            },
        ]
        return {
            "sections": [section for section in sections if section["rows"]],
            "payable": round_amount(payable, "0.01"),
        }

    def _u30_form_filename(self):
        return "U30" + self._tax_detail_filename()[7:-4]

    def action_print_u30_form(self):
        self.ensure_one()
        self.check_access("read")
        if self.kind != "u30":
            raise UserError(self.env._("Only VAT statements have a U30 form."))
        return self.env.ref(FORM_REPORT).report_action(self, config=False)
