# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from collections import defaultdict
from decimal import Decimal
from functools import cache

from markupsafe import Markup

from odoo import Command, api, models
from odoo.exceptions import UserError
from odoo.tools import formatLang

from .tax_statement import (
    INPUT_CREDITS,
    SUMMARY_NUMBERS,
    TAX_DUE,
    TAX_NUMBERS,
    U30_NUMBERS,
    U30_RATES,
    round_amount,
)
from .tax_statement_detail import AMOUNT_COLUMNS, _subtotal, _tax_difference

MAX_ROUNDING_DIFFERENCE = Decimal("1.00")
SETTLEMENT_DUE = f"056 {TAX_DUE} 062".split()
SETTLEMENT_CREDIT = f"{INPUT_CREDITS} 063 067 090".split()


# Keep the settlement workflow separate from form rendering and review.
class TaxStatement(models.Model):
    # pylint: disable-next=consider-merging-classes-inherited
    _inherit = "l10n.at.tax.statement"

    @api.depends(
        "company_id.l10n_at_settlement_account_id",
        "company_id.l10n_at_settlement_journal_id",
        "kind",
        "state",
        "settlement_snapshot",
        "settlement_move_id",
    )
    def _compute_can_book_settlement(self):
        for statement in self:
            company = statement.company_id
            statement.can_book_settlement = bool(
                statement.kind == "u30"
                and statement.state == "done"
                and statement.settlement_snapshot
                and not statement.settlement_move_id
                and company.l10n_at_settlement_account_id
                and company.l10n_at_settlement_journal_id
            )

    @api.model
    def _get_settlement_effects(self, amounts):
        """Return how each U30 code adds to (+) or deducts from (-) the VAT payable.

        ``amounts`` maps U30 numbers without the ``KZ`` prefix to Decimals.
        """
        effects = {}
        for number, amount in amounts.items():
            if not amount:
                continue
            if rate := U30_RATES.get(number):
                # Tax on a reported base is rounded per U30 code, not per document.
                effects[number] = (rate, round_amount(amount * rate, "0.01"))
            elif number in SETTLEMENT_DUE:
                effects[number] = (None, amount)
            elif number in SETTLEMENT_CREDIT:
                effects[number] = (None, -amount)
        return effects

    def _build_settlement_snapshot(self, lines, tax_accounts, sources, tags):
        amounts = {line["code"][2:]: line["amount"] for line in lines}
        effects = self._get_settlement_effects(amounts)
        declared = sum((effect for _rate, effect in effects.values()), Decimal(0))
        control = self._build_tax_control(tax_accounts, effects, sources, tags)
        return {
            "declared": str(round_amount(declared, "0.01")),
            "tax_accounts": {
                str(account_id): str(rounded)
                for account_id, balance in tax_accounts.items()
                if (rounded := round_amount(balance, "0.01"))
            },
            "tax_control": control,
        }

    def _get_tax_control_expected(self, effects, sources, tags):
        accounts_by_number = defaultdict(set)
        numbers_by_tax_line = {}
        tax_groups = defaultdict(list)

        @cache
        def tax_codes(repartition):
            return {tags[tag.id] for tag in repartition.tag_ids if tag.id in tags}

        @cache
        def accounts_from_base(taxes, is_refund, code):
            taxes = taxes.flatten_taxes_hierarchy()
            repartition_lines = (
                taxes.refund_repartition_line_ids
                if is_refund
                else taxes.invoice_repartition_line_ids
            )
            matching_taxes = {
                line.tax_id
                for line in repartition_lines
                if line.repartition_type == "base" and code in tax_codes(line)
            }
            tax_lines = [
                line
                for line in repartition_lines
                if line.repartition_type == "tax"
                and line.factor_percent
                and line.tax_id in matching_taxes
                and f"{code[:-5]}_tax" in tax_codes(line)
            ]
            accounts = {line.account_id.id for line in tax_lines}
            if not matching_taxes or matching_taxes.difference(
                line.tax_id for line in tax_lines
            ):
                accounts.add(False)
            return accounts

        for code, lines in sources.items():
            number = code[3:6]
            tax_sign = -1 if number in SETTLEMENT_DUE else 1
            for line, amount in lines.items():
                repartition = line.tax_repartition_line_id
                if code.endswith("_base") and not repartition:
                    accounts_by_number[number].update(
                        accounts_from_base(line.tax_ids, line.is_refund, code)
                    )
                if repartition:
                    numbers_by_tax_line.setdefault(line, set())
                if not (code.endswith("_tax") or number in TAX_NUMBERS):
                    continue
                accounts_by_number[number].add(line.account_id.id)
                if repartition.account_id == line.account_id and code in tax_codes(
                    repartition
                ):
                    numbers_by_tax_line[line].add(number)
                    if number in TAX_NUMBERS:
                        key = (number, line.account_id.id, line.move_id.id, repartition)
                        tax_groups[key].append((line, amount * tax_sign))
                else:
                    accounts_by_number[number].add(False)

        tax_amounts = self._tax_amounts_from_base(tax_groups)
        unmapped = {
            line.account_id.id
            for line, numbers in numbers_by_tax_line.items()
            if len(numbers) != 1
        }
        expected = defaultdict(Decimal)
        for number, accounts in accounts_by_number.items():
            if False in accounts:
                unmapped.update(accounts)
            elif number in tax_amounts:
                # Tax-only codes already give the tax amount on each tagged line.
                for account, amount in tax_amounts[number].items():
                    expected[account] += round_amount(amount, "0.01")
            elif len(accounts) == 1:
                # Convert VAT payable to the account's debit/credit convention.
                expected[next(iter(accounts))] -= effects.get(number, (None, 0))[1]
            else:
                unmapped.update(accounts)
        return {
            account: amount
            for account, amount in expected.items()
            if account not in unmapped
        }

    @api.model
    def _tax_amounts_from_base(self, tax_groups):
        tax_amounts = defaultdict(lambda: defaultdict(Decimal))
        for (number, account, _move, _repartition), group in tax_groups.items():
            tax_amounts[number][account] += self._tax_from_base(group)
        return tax_amounts

    @api.model
    def _tax_from_base(self, group):
        """Return the tagged amount of the tax lines of one document, tax
        distribution and account as base × rate, like a tax advisor's tax control,
        so that a booked tax differing from its base shows up as a difference.

        ``group`` holds ``(line, amount)`` pairs. Keep the booked amount where no
        base is known.
        """
        amount = sum((amount for _line, amount in group), Decimal(0))
        lines = [line for line, _amount in group]
        tax = lines[0].tax_line_id
        booked = abs(sum((Decimal(str(line.balance)) for line in lines), Decimal(0)))
        if not (
            tax.amount_type == "percent"
            and booked
            and all(line.tax_base_amount for line in lines)
        ):
            return amount
        rate = Decimal(str(tax.amount)) / 100
        factor = (
            abs(Decimal(str(lines[0].tax_repartition_line_id.factor_percent))) / 100
        )
        bases = [abs(Decimal(str(line.tax_base_amount))) for line in lines]
        candidates = [sum(bases, Decimal(0))]
        if len(set(bases)) == 1 and len(bases) > 1:
            # Imported entries may repeat the document's base on each tax line.
            candidates.append(bases[0])
        # The stored base is not signed like the tax line on refunds: compare
        # magnitudes and keep the sign of the booked tax.
        expected = min(
            (round_amount(base * rate * factor, "0.01") for base in candidates),
            key=lambda value: abs(value - booked),
        )
        return amount * expected / booked

    def _build_tax_control(self, tax_accounts, effects, sources, tags):
        if not tax_accounts:
            return {}
        expected = self._get_tax_control_expected(effects, sources, tags)
        balances = self.env["account.move.line"]._read_group(
            [
                ("account_id", "in", list(tax_accounts)),
                ("company_id", "=", self.company_id.id),
                ("parent_state", "=", "posted"),
                ("date", ">=", self.date_from),
                ("date", "<=", self.date_to),
            ],
            ["account_id"],
            ["balance:sum"],
        )
        control = {}
        for account, balance in balances:
            booked = round_amount(balance, "0.01")
            tax = expected.get(account.id)
            control[str(account.id)] = {
                "label": f"{account.code} {account.name}",
                "input_vat": account.internal_group == "asset",
                "booked": str(booked),
                "expected": None if tax is None else str(tax),
                "difference": None if tax is None else str(booked - tax),
            }
        return control

    def _get_settlement_amounts(self, snapshot, *, for_report=False):
        declared = Decimal(snapshot["declared"])
        accounts = snapshot.get("tax_accounts")
        if for_report and "tax_control" in snapshot:
            accounts = {
                account: values["booked"]
                for account, values in snapshot["tax_control"].items()
            }
        booked = (
            -sum((Decimal(balance) for balance in accounts.values()), Decimal(0))
            if accounts is not None
            else None
        )
        return {
            "declared": declared,
            "booked": booked,
            "difference": declared - booked if booked is not None else None,
        }

    def _lock_settlement(self):
        # Booking and reopening must see the same committed state and settlement link.
        fields = ["state", "settlement_move_id", "settlement_snapshot"]
        self.flush_recordset(fields)
        self.env.cr.execute(
            "SELECT id FROM l10n_at_tax_statement WHERE id = %s FOR UPDATE", [self.id]
        )
        self.invalidate_recordset(fields)

    def _settlement_reference(self):
        period = self.date_from.strftime("%m/%Y")
        if self.period == "quarter":
            period = f"Q{(self.date_from.month - 1) // 3 + 1}/{self.date_from.year}"
        return self.env._("VAT Statement %(period)s", period=period)

    def _create_settlement_move(self):
        self = self.with_company(self.company_id)
        company = self.company_id
        clearing = company.l10n_at_settlement_account_id
        journal = company.l10n_at_settlement_journal_id
        rounding = company.l10n_at_settlement_rounding_account_id
        if not clearing or not journal:
            raise UserError(
                self.env._("Set a VAT settlement account and journal in Settings.")
            )
        company._check_l10n_at_settlement_configuration()
        amounts = self._get_settlement_amounts(self.settlement_snapshot)
        difference = amounts["difference"]
        self._check_settlement_difference(difference, rounding)
        balances = {
            int(account_id): Decimal(balance)
            for account_id, balance in self.settlement_snapshot["tax_accounts"].items()
        }
        accounts = self.env["account.account"].browse(sorted(balances)).exists()
        if len(accounts) != len(balances):
            raise UserError(
                self.env._("A VAT account in this settlement no longer exists.")
            )
        if clearing in accounts or (difference and rounding in (accounts | clearing)):
            raise UserError(
                self.env._("Use separate accounts for VAT, settlement and rounding.")
            )

        ref = self._settlement_reference()
        lines = [
            self._settlement_line(account, account.name, -balances[account.id])
            for account in accounts
            if balances[account.id]
        ]
        if amounts["declared"]:
            lines.append(
                self._settlement_line(
                    clearing,
                    self.env._("VAT Payable %(statement)s", statement=ref),
                    -amounts["declared"],
                )
            )
        if difference:
            lines.append(
                self._settlement_line(
                    rounding,
                    self.env._("VAT Rounding %(statement)s", statement=ref),
                    difference,
                )
            )
        if not lines:
            raise UserError(self.env._("There are no VAT amounts to settle."))

        move = (
            self.env["account.move"]
            .with_context(skip_computed_taxes=True)
            .create(
                {
                    "move_type": "entry",
                    "company_id": company.id,
                    "currency_id": self.currency_id.id,
                    "journal_id": journal.id,
                    "date": self.date_to,
                    "ref": ref,
                    "line_ids": lines,
                }
            )
        )
        # Keep the period-end date rather than letting posting move it past a lock.
        move._check_fiscal_lock_dates()
        move._post(soft=False)
        return move

    def _post_settlement_note(self, move):
        # The tax detail PDF documents the entry, so keep a copy on it for auditors.
        detail = self.with_context(bin_size=False).detail_file
        attachments = []
        if detail and self.detail_filename:
            attachments.append((self.detail_filename, base64.b64decode(detail)))
        # Do not let account try to import the PDF into the posted entry.
        move.with_context(no_new_invoice=True).message_post(
            body=Markup(self.env._("Booked from %(statement)s."))
            % {
                "statement": self._get_html_link(title=self._settlement_reference()),
            },
            attachments=attachments,
            subtype_xmlid="mail.mt_note",
        )

    def _check_settlement_difference(self, difference, rounding):
        if not difference:
            return
        amount = formatLang(self.env, float(difference), currency_obj=self.currency_id)
        if abs(difference) > MAX_ROUNDING_DIFFERENCE:
            limit = formatLang(
                self.env, float(MAX_ROUNDING_DIFFERENCE), currency_obj=self.currency_id
            )
            raise UserError(
                self.env._(
                    "The VAT difference of %(amount)s exceeds the limit of %(limit)s.",
                    amount=amount,
                    limit=limit,
                )
            )
        if not rounding:
            raise UserError(
                self.env._(
                    "Set a VAT rounding account to book the difference of %(amount)s.",
                    amount=amount,
                )
            )

    def _settlement_line(self, account, name, balance):
        return Command.create(
            {
                "account_id": account.id,
                "name": name,
                "balance": float(balance),
                "tax_ids": [Command.clear()],
            }
        )

    def _reverse_settlement_move(self):
        move = self.settlement_move_id.with_company(self.company_id).with_context(
            skip_computed_taxes=True
        )
        move.ensure_one()
        if move.state != "posted" or move.reversal_move_ids.filtered_domain(
            [("state", "=", "posted")]
        ):
            raise UserError(
                self.env._("The VAT settlement entry must be posted and unreversed.")
            )
        move._check_fiscal_lock_dates()
        move._reverse_moves(
            default_values_list=[
                {
                    "date": move.date,
                    "ref": self.env._("Reversal of %(statement)s", statement=move.ref),
                }
            ],
            cancel=True,
        )

    def action_view_settlement(self):
        self.ensure_one()
        self.check_access("read")
        move = self.settlement_move_id
        if self.kind != "u30" or not move:
            raise UserError(self.env._("This statement has no VAT settlement entry."))
        move.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("VAT Settlement Entry"),
            "res_model": "account.move",
            "view_mode": "form",
            "views": [(False, "form")],
            "res_id": move.id,
        }

    def _get_u30_code_labels(self):
        _ = self.env._
        return {
            "000": _("Total supplies and services"),
            "001": _("Own consumption"),
            "021": _("Supplies subject to reverse charge"),
            "011": _("Export deliveries"),
            "012": _("Contract processing for exports"),
            "015": _("Other exemptions with input tax deduction"),
            "017": _("Intra-Community supplies"),
            "018": _("Intra-Community supplies of new vehicles"),
            "019": _("Exempt real estate sales"),
            "016": _("Small business exemption"),
            "020": _("Other exemptions without input tax deduction"),
            "022": _("Standard rate 20%"),
            "124": _("Reduced rate 4.9%"),
            "029": _("Reduced rate 10%"),
            "006": _("Reduced rate 13%"),
            "037": _("Special rate 19%"),
            "052": _("Additional tax rate 10%"),
            "007": _("Additional tax rate 7%"),
            "056": _("VAT due under § 11, § 16 or Art. 7"),
            "057": _("Reverse charge under § 19(1), (1c), (1e) or Art. 25"),
            "048": _("Reverse charge on construction services"),
            "044": _("Reverse charge under § 19(1b)"),
            "032": _("Reverse charge under § 19(1d)"),
            "070": _("Total intra-Community acquisitions"),
            "071": _("Exempt intra-Community acquisitions"),
            "072": _("Intra-Community acquisitions at 20%"),
            "125": _("Intra-Community acquisitions at 4.9%"),
            "073": _("Intra-Community acquisitions at 10%"),
            "008": _("Intra-Community acquisitions at 13%"),
            "088": _("Intra-Community acquisitions at 19%"),
            "076": _("Acquisitions taxed in the destination country"),
            "077": _("Acquisitions deemed taxed under Art. 25(2)"),
            "060": _("Input VAT (excluding amounts reported separately)"),
            "061": _("Import VAT paid"),
            "083": _("Import VAT charged to the tax account"),
            "065": _("Input VAT on intra-Community acquisitions"),
            "066": _(
                "Input VAT on reverse charge under § 19(1), (1c), (1e) or Art. 25"
            ),
            "082": _("Input VAT on reverse charge for construction services"),
            "087": _("Input VAT on reverse charge under § 19(1b)"),
            "089": _("Input VAT on reverse charge under § 19(1d)"),
            "064": _("Input VAT on intra-Community supplies of new vehicles"),
            "062": _("Non-deductible input VAT"),
            "063": _("Input VAT adjustment under § 12"),
            "067": _("Input VAT adjustment under § 16"),
            "090": _("Other adjustments"),
        }

    def _get_tax_detail_amount_formatter(self, *, digits=None):
        lang = self.company_id.partner_id.lang or self.env.lang
        env = self.with_context(lang=lang).env
        if digits is None:
            digits = self.currency_id.decimal_places

        def format_amount(amount):
            return formatLang(env, float(amount), digits=digits, grouping=True)

        return format_amount

    def _get_tax_detail_sections(self, rows):
        by_code = defaultdict(lambda: defaultdict(list))
        for row in sorted(rows, key=lambda row: (row["date"], row["move_name"])):
            if row["code"][2:] not in SUMMARY_NUMBERS:
                by_code[row["code"]][row["rate"] or ""].append(
                    dict(row, difference=_tax_difference(row))
                )
        sections = []
        labels = self._get_u30_code_labels()
        for number in U30_NUMBERS:
            code = f"KZ{number}"
            if by_rate := by_code.get(code):
                sections.append(
                    {
                        "code": code,
                        "label": f"KZ {number} – {labels[number]}",
                        "rates": [
                            {"rate": rate, "rows": rows, "subtotal": _subtotal(rows)}
                            for rate, rows in sorted(by_rate.items())
                        ],
                        "total": _subtotal(
                            row for rate_rows in by_rate.values() for row in rate_rows
                        ),
                    }
                )
        return sections

    def _get_tax_report_numbers(self):
        def tax_number(number):
            return f"{number[:2]} {number[2:5]}/{number[5:]}" if number else None

        company = self.company_id
        return {
            "tax_number": tax_number(company.l10n_at_fastnr),
            "submitter_tax_number": tax_number(company.l10n_at_submitter_fastnr),
        }

    def _get_tax_detail_report_data(self):
        self.ensure_one()
        self.check_access("read")
        if self.kind != "u30" or (self.state == "done" and not self.detail_date):
            raise UserError(self.env._("This statement has no tax detail report."))
        if self.state == "done":
            amounts = self._get_u30_form_amounts()
            rows = self.detail_ids._get_snapshot_rows()
            date = self.detail_date
            snapshot = self.settlement_snapshot or {}
        else:
            lines, rows, snapshot = self._get_u30_data(with_details=True)
            amounts = {line["code"][2:]: line["amount"] for line in lines}
            date = self._tax_detail_today()

        form = self._get_u30_form_data(amounts, compact=True)
        settlement = self._get_settlement_amounts(
            {"declared": form["payable"], **snapshot}, for_report=True
        )
        effects = self._get_settlement_effects(amounts)
        settlement["credit"] = sum(
            (effects[number][1] for number in SETTLEMENT_CREDIT if number in effects),
            Decimal(0),
        )
        settlement["due"] = form["payable"] - settlement["credit"]
        tax_control = snapshot.get("tax_control")

        return {
            **self._get_tax_report_numbers(),
            "date": date,
            "settlement": settlement,
            "form": form,
            "tax_control": (
                sorted(tax_control.values(), key=lambda row: row["label"])
                if tax_control is not None
                else None
            ),
            "sections": self._get_tax_detail_sections(rows),
            "amount_columns": AMOUNT_COLUMNS,
        }
