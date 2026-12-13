# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from collections import defaultdict
from decimal import Decimal
from functools import cache

from odoo import api, fields, models

from .tax_statement import TAX_NUMBERS, U30_RATES, round_amount

AMOUNT_COLUMNS = ("base_amount", "tax_amount", "difference")


def _tax_difference(row):
    rate = U30_RATES.get(row["code"][2:])
    if rate is None or row["base_amount"] is None:
        return None
    expected = round_amount(Decimal(str(row["base_amount"])) * rate, "0.01")
    return round_amount(row["tax_amount"] or 0, "0.01") - expected


def _subtotal(rows):
    totals = dict.fromkeys(AMOUNT_COLUMNS)
    for row in rows:
        for column in AMOUNT_COLUMNS:
            amount = row[column]
            if amount is not None:
                totals[column] = (totals[column] or Decimal(0)) + Decimal(str(amount))
    return totals


class TaxStatementDetail(models.Model):
    _name = "l10n.at.tax.statement.detail"
    _description = "Austrian Tax Statement Detail"
    _rec_name = "move_name"
    _order = "date, move_name, id"

    statement_id = fields.Many2one(
        "l10n.at.tax.statement", required=True, ondelete="cascade", index=True
    )
    currency_id = fields.Many2one(related="statement_id.currency_id")
    code = fields.Char(string="Tax Code", required=True)
    move_id = fields.Many2one("account.move", string="Document", ondelete="set null")
    move_name = fields.Char(string="Document Number", required=True)
    date = fields.Date(required=True)
    account_codes = fields.Char(string="Accounts")
    label = fields.Char(string="Description")
    rate = fields.Char(string="Tax Rate")
    base_amount = fields.Monetary(string="Tax Base")
    tax_amount = fields.Monetary()
    has_base_amount = fields.Boolean()
    has_tax_amount = fields.Boolean()

    @api.model
    def _get_detail_values(self, company, tagged_details, tag_ids_by_number):
        tax_model = self.env["account.tax"]

        @cache
        def base_taxes(tax_ids):
            return tax_model.browse(tax_ids).flatten_taxes_hierarchy()

        @cache
        def base_tags(tax):
            return set(tax.get_tax_tags(False, "base").ids) | set(
                tax.get_tax_tags(True, "base").ids
            )

        @cache
        def rate_label(tax):
            if tax.amount_type == "percent":
                return f"{Decimal(str(tax.amount)).normalize():f}%"
            return tax.name

        groups = {}
        for number, line, amount in tagged_details:
            taxes = line.tax_line_id
            if not taxes:
                taxes = list(base_taxes(tuple(line.tax_ids.ids)))
                matching = [
                    tax for tax in taxes if base_tags(tax) & tag_ids_by_number[number]
                ]
                taxes = matching or taxes
            # A base shared by stacked taxes contributes once to a common tax code.
            rate = " / ".join(sorted({rate_label(tax) for tax in taxes}))
            key = (number, rate, line.move_id)
            group = groups.setdefault(
                key, {"sources": {}, "taxes": {}, "amount": Decimal(0)}
            )
            group["sources"][line.id] = line
            group["taxes"].update((tax.id, tax) for tax in taxes)
            group["amount"] += amount

        move_ids = sorted({move.id for _number, _rate, move in groups})
        if not move_ids:
            return []
        counterparts = self._get_counterparts(company, move_ids, base_taxes)
        return [
            self._prepare_detail_row(number, rate, move, group, *counterparts)
            for (number, rate, move), group in groups.items()
        ]

    @api.model
    def _get_counterparts(self, company, move_ids, base_taxes):
        lines = (
            self.env["account.move.line"]
            .with_company(company)
            .search(
                [
                    ("company_id", "=", company.id),
                    ("move_id", "in", move_ids),
                    "|",
                    ("tax_line_id", "!=", False),
                    ("tax_ids", "!=", False),
                ]
            )
        )
        bases = defaultdict(list)
        taxes = defaultdict(list)
        for line in lines:
            if line.tax_line_id:
                taxes[line.move_id.id, line.tax_line_id.id].append(line)
            else:
                for tax in base_taxes(tuple(line.tax_ids.ids)):
                    bases[line.move_id.id, tax.id].append(line)
        return bases, taxes

    @api.model
    def _prepare_detail_row(self, number, rate, move, group, bases, taxes):
        origin = move.tax_cash_basis_origin_move_id or move
        is_sale = origin.is_sale_document(include_receipts=True)
        is_purchase = origin.is_purchase_document(include_receipts=True)
        is_tax_code = number in TAX_NUMBERS

        def sign(tax):
            return (
                -1 if is_sale or (not is_purchase and tax.type_tax_use == "sale") else 1
            )

        base_lines = {}
        tax_amount = None
        for tax in group["taxes"].values():
            tax_sign = sign(tax)
            if is_tax_code:
                for line in bases[move.id, tax.id]:
                    base_lines[line.id] = (line, tax_sign)
                continue
            if not (tax_lines := taxes[move.id, tax.id]):
                continue
            # For reverse charge and intra-EU acquisitions, use the liability side.
            liability = [
                line
                for line in tax_lines
                if line.tax_repartition_line_id.factor_percent < 0
            ]
            tax_amount = (tax_amount or Decimal(0)) + sum(
                Decimal(str(line.balance)) * tax_sign * (-1 if liability else 1)
                for line in (liability or tax_lines)
            )

        amount = round_amount(group["amount"], "0.01")
        if is_tax_code:
            base_amount = None
            if base_lines:
                base_amount = round_amount(
                    sum(
                        Decimal(str(line.balance)) * factor
                        for line, factor in base_lines.values()
                    ),
                    "0.01",
                )
            tax_amount = amount
            account_lines = [line for line, _factor in base_lines.values()]
        else:
            base_amount = amount
            account_lines = [
                line for line in group["sources"].values() if not line.tax_line_id
            ]

        account_codes = {line.account_id.code for line in account_lines}
        accounts = sorted(filter(None, account_codes))
        if len(accounts) > 3:
            accounts = [*accounts[:3], "…"]
        label = self._get_document_label(move, origin, account_lines, group["sources"])
        if tax_amount is not None:
            tax_amount = round_amount(tax_amount, "0.01")
        return {
            "code": f"KZ{number}",
            "move_id": move.id,
            "move_name": move.name,
            "date": move.date,
            "account_codes": ", ".join(accounts),
            "label": label,
            "rate": rate,
            "base_amount": base_amount,
            "tax_amount": tax_amount,
            "has_base_amount": base_amount is not None,
            "has_tax_amount": tax_amount is not None,
        }

    @api.model
    def _get_document_label(self, move, origin, account_lines, sources):
        partner = move.partner_id or origin.partner_id
        if partner:
            if origin.is_purchase_document(include_receipts=True) and origin.ref:
                return f"{partner.name} – {origin.ref}"
            return partner.name
        return next(
            (line.name for line in account_lines if line.name),
            next((line.name for line in sources.values() if line.name), move.ref),
        )

    def _get_snapshot_rows(self):
        return [
            {
                "code": row.code,
                "move_name": row.move_name,
                "date": row.date,
                "account_codes": row.account_codes,
                "label": row.label,
                "rate": row.rate,
                "base_amount": (
                    row.base_amount
                    if row.has_base_amount or row.code[2:] not in TAX_NUMBERS
                    else None
                ),
                "tax_amount": row.tax_amount if row.has_tax_amount else None,
            }
            for row in self
        ]
