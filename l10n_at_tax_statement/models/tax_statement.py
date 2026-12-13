# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import re
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from lxml import etree

from odoo import Command, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import config, date_utils, file_open

NEW_SCHEMA = date(2026, 7, 1)
SALES = "022 124 029 006 037 052 007"
ACQUISITIONS = "072 125 073 008 088"
EXEMPT = "011 012 015 017 018 019 016 020"
TAX_DUE = "057 048 044 032"
INPUT_CREDITS = "060 061 083 065 066 082 087 089 064"
INPUT = f"{INPUT_CREDITS} 062 063 067 090"
BASES = (SALES + " " + ACQUISITIONS).split()
REVERSED = (ACQUISITIONS + " " + TAX_DUE + " 070 071 076 077").split()
U30_NUMBERS = (
    f"000 001 021 {EXEMPT} {SALES} 056 {TAX_DUE} 070 071 "
    f"{ACQUISITIONS} 076 077 {INPUT}"
).split()
TAX_NUMBERS = set(f"056 {TAX_DUE} {INPUT}".split())
SUMMARY_NUMBERS = {"000", "070"}
U30_RATES = {
    "022": Decimal("0.20"),
    "124": Decimal("0.049"),
    "029": Decimal("0.10"),
    "006": Decimal("0.13"),
    "037": Decimal("0.19"),
    "052": Decimal("0.10"),
    "007": Decimal("0.07"),
    "072": Decimal("0.20"),
    "125": Decimal("0.049"),
    "073": Decimal("0.10"),
    "008": Decimal("0.13"),
    "088": Decimal("0.19"),
}
DETAIL_REPORT = "l10n_at_tax_statement.action_tax_statement_report"
SCHEMA_PREFIX = "l10n_at_tax_statement/data/BMF_ERKLAERUNGS_UEBERMITTLUNG_U30_"


def xml_element(parent, name, value, value_type=None):
    element = etree.SubElement(parent, name)
    if value_type:
        element.set("type", value_type)
    element.text = str(value)
    return element


def round_amount(amount, precision):
    return Decimal(str(amount)).quantize(Decimal(precision), rounding=ROUND_HALF_UP)


class TaxStatement(models.Model):
    _name = "l10n.at.tax.statement"
    _description = "Austrian Tax Statement"
    _rec_name = "date_from"
    _order = "date_from desc, id desc"

    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    kind = fields.Selection(
        [("u30", "VAT Statement (U30)")], required=True, default="u30"
    )
    period = fields.Selection(
        [("month", "Month"), ("quarter", "Quarter")], required=True, default="month"
    )
    date_from = fields.Date(string="Period Start", required=True)
    date_to = fields.Date(string="Period End", compute="_compute_date_to", store=True)
    state = fields.Selection(
        [("draft", "Draft"), ("done", "Completed")], required=True, default="draft"
    )
    package_number = fields.Integer(
        required=True,
        default=lambda self: self._next_package_number(self.env.company.id),
    )
    record_number = fields.Integer(required=True, default=1)
    exemption_code = fields.Char(string="Exemption Reference (VST)")
    is_correction = fields.Boolean(string="Correction")
    has_submission = fields.Boolean(string="Previously Submitted", copy=False)
    is_submitted = fields.Boolean(string="Current XML Submitted", copy=False)
    apply_credit = fields.Boolean(string="Apply Credit to Other Taxes (ARE)")
    send_receipts = fields.Boolean(string="Receipts Sent by Post (REPO)")
    line_ids = fields.One2many("l10n.at.tax.statement.line", "statement_id")
    xml_file = fields.Binary(attachment=False, copy=False)
    detail_ids = fields.One2many(
        "l10n.at.tax.statement.detail", "statement_id", string="Tax Details", copy=False
    )
    detail_file = fields.Binary(string="Tax Detail PDF", copy=False, readonly=True)
    detail_filename = fields.Char(
        string="Tax Detail Filename", copy=False, readonly=True
    )
    detail_date = fields.Date(string="Tax Detail Date", copy=False, readonly=True)
    settlement_snapshot = fields.Json(
        string="VAT Settlement Snapshot", copy=False, readonly=True
    )
    settlement_move_id = fields.Many2one(
        "account.move",
        string="VAT Settlement Entry",
        copy=False,
        readonly=True,
        ondelete="restrict",
    )
    can_book_settlement = fields.Boolean(
        string="Can Book VAT Settlement", compute="_compute_can_book_settlement"
    )

    _sql_constraints = [
        (
            "company_kind_period_unique",
            "UNIQUE(company_id, kind, date_from, period)",
            "A statement already exists for this company, type and period.",
        ),
        (
            "numbers_range",
            "CHECK(package_number BETWEEN 1 AND 999999999 "
            "AND record_number BETWEEN 1 AND 999999999)",
            "Package and record numbers must be between 1 and 999999999.",
        ),
    ]

    def _completion_reset_values(self):
        return {
            "detail_file": False,
            "detail_filename": False,
            "detail_date": False,
            "settlement_snapshot": False,
            "settlement_move_id": False,
        }

    @api.depends("date_from", "period")
    def _compute_date_to(self):
        for statement in self:
            statement.date_to = statement.date_from and date_utils.end_of(
                statement.date_from, statement.period
            )

    @api.constrains("date_from", "period", "company_id")
    def _check_period(self):
        for statement in self:
            if statement.date_from != date_utils.start_of(
                statement.date_from, statement.period
            ):
                raise ValidationError(self.env._("Enter the first day of the period."))
            statement._check_company_configuration()

    def _check_company_configuration(self):
        if (
            self.company_id.account_fiscal_country_id.code != "AT"
            or self.currency_id.name != "EUR"
        ):
            raise ValidationError(self.env._("Select an Austrian company using EUR."))

    @api.model_create_multi
    def create(self, vals_list):
        defaults = {
            **self._completion_reset_values(),
            "detail_ids": [],
            "state": "draft",
            "line_ids": [],
            "xml_file": False,
            "has_submission": False,
            "is_submitted": False,
        }
        vals_list = [dict(vals, **defaults) for vals in vals_list]
        reserved = defaultdict(set)
        next_numbers = {}
        default_company = self.default_get(["company_id"])["company_id"]
        for vals in vals_list:
            vals.setdefault("company_id", default_company)
            if vals.get("package_number"):
                reserved[vals["company_id"]].add(vals["package_number"])
        for vals in vals_list:
            if vals.get("package_number"):
                continue
            company_id = vals["company_id"]
            if company_id not in next_numbers:
                next_numbers[company_id] = self._next_package_number(company_id)
            number = next_numbers[company_id]
            while number in reserved[company_id] or self.search_count(
                [("company_id", "=", company_id), ("package_number", "=", number)],
                limit=1,
            ):
                number = number % 999999999 + 1
            vals["package_number"] = number
            reserved[company_id].add(number)
            next_numbers[company_id] = number % 999999999 + 1
        return super().create(vals_list)

    @api.model
    def _next_package_number(self, company_id):
        """Next free package number of the company, so users need not invent one."""
        last = self.search(
            [("company_id", "=", company_id)], order="package_number desc", limit=1
        )
        return (last.package_number or 0) % 999999999 + 1

    def write(self, vals):
        protected = {
            "state",
            "line_ids",
            "xml_file",
            "has_submission",
            "is_submitted",
            "detail_ids",
            *self._completion_reset_values(),
        }
        if protected.intersection(vals) or any(
            statement.state == "done" for statement in self
        ):
            raise UserError(self.env._("Reopen the statement before editing it."))
        if any(self.mapped("has_submission")) and (
            {"company_id", "kind", "period", "date_from", "date_to"}.intersection(vals)
            or ("is_correction" in vals and not vals["is_correction"])
        ):
            raise UserError(
                self.env._(
                    "Keep the period and correction status of a submitted statement."
                )
            )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_if_completed(self):
        if any(statement.state == "done" for statement in self):
            raise UserError(self.env._("Reopen the statement before deleting it."))
        if any(self.mapped("has_submission")):
            raise UserError(self.env._("A submitted statement cannot be deleted."))

    def _get_statement_tags(self, codes, optional_codes):
        report = self.env.ref("l10n_at.tax_report")
        expressions = {
            expr.report_line_id.code: expr
            for expr in report.line_ids.expression_ids
            if expr.engine == "tax_tags" and expr.label == "balance"
        }
        tags = {}
        for code in (*codes, *optional_codes):
            matching = expressions.get(code, self.env["account.report.expression"])
            matching = matching._get_matching_tags()
            if not matching and code in codes:
                raise UserError(self.env._("Missing Austrian tax tags for %s.", code))
            tags.update(dict.fromkeys(matching.ids, code))
        return tags

    def _tagged_amounts(self, codes, optional_codes=()):
        return self._tagged_amounts_for_tags(
            self._get_statement_tags(codes, optional_codes)
        )

    def _tagged_amounts_for_tags(self, tags):
        move_lines = self.env["account.move.line"]
        domain = [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "=", "posted"),
            ("date", ">=", self.date_from),
            ("date", "<=", self.date_to),
            ("tax_tag_ids", "in", list(tags)),
        ]
        yield from self._get_tagged_line_amounts(
            move_lines.search(domain + move_lines._get_tax_exigible_domain()), tags
        )

    def _get_tagged_line_amounts(self, move_lines, tags):
        for line in move_lines:
            for tag in line.tax_tag_ids:
                if tag.id in tags:
                    amount = Decimal(str(line.balance))
                    # Both Odoo sign flags apply, including on refund repartition lines.
                    if line.tax_tag_invert != tag.tax_negate:
                        amount = -amount
                    yield tags[tag.id], line, amount

    def _get_statement_lines(self):
        return self._get_u30_data()[0]

    def _get_u30_data(self, with_details=False):
        self = self.with_company(self.company_id)
        codes = {
            f"AT_{number}" + ("_base" if number in BASES else ""): number
            for number in U30_NUMBERS
        }
        optional = ["AT_124_base", "AT_125_base"] if self.date_from < NEW_SCHEMA else []
        if with_details:
            optional += [
                f"AT_{number}_tax"
                for number in BASES
                if self.date_from >= NEW_SCHEMA or number not in {"124", "125"}
            ]
        tags = self._get_statement_tags(sorted(codes.keys() - set(optional)), optional)
        totals = defaultdict(Decimal)
        sources = defaultdict(set)
        tagged_details = []
        tax_accounts = defaultdict(Decimal)
        tax_control_sources = defaultdict(lambda: defaultdict(Decimal))
        tax_line_ids = set()
        for code, line, amount in self._tagged_amounts_for_tags(tags):
            number = codes.get(code)
            amount = -amount if number in REVERSED else amount
            if with_details:
                tax_control_sources[code][line] += amount
            if (
                with_details
                and line.id not in tax_line_ids
                and line.tax_line_id
                and line.account_id.internal_group in ("asset", "liability")
            ):
                tax_line_ids.add(line.id)
                tax_accounts[line.account_id.id] += Decimal(str(line.balance))
            if number is None:
                continue
            totals[number] += amount
            sources[number].add(line.id)
            if with_details and number not in SUMMARY_NUMBERS:
                tagged_details.append((number, line, amount))
        if ambiguous := sources["076"] & sources["077"]:
            moves = self.env["account.move.line"].browse(sorted(ambiguous)).move_id
            raise UserError(
                self.env._(
                    "The same base is tagged for KZ076 and KZ077 "
                    "on these documents: %s",
                    ", ".join(sorted(moves.mapped("name"))),
                )
            )
        lines = [
            {
                "code": f"KZ{number}",
                "amount": round_amount(totals[number], "0.01"),
                "move_line_ids": [Command.set(sorted(sources[number]))],
            }
            for number in U30_NUMBERS
            if number == "000" or sources[number]
        ]
        if not with_details:
            return lines, [], None
        tag_ids_by_number = defaultdict(set)
        for tag_id, code in tags.items():
            if code in codes:
                tag_ids_by_number[codes[code]].add(tag_id)
        details = self.env["l10n.at.tax.statement.detail"]._get_detail_values(
            self.company_id, tagged_details, tag_ids_by_number
        )
        settlement = self._build_settlement_snapshot(
            lines, tax_accounts, tax_control_sources, tags
        )
        return lines, details, settlement

    def _check_u30(self, amounts):
        def total(numbers):
            return sum(amounts.get(number, 0) for number in numbers.split())

        if "000" not in amounts:
            raise UserError(self.env._("KZ000 is required even for a zero return."))
        taxable = total("000 001") - total("021")
        exempt = total(EXEMPT)
        if exempt > taxable:
            raise UserError(self.env._("Tax-exempt sales exceed taxable turnover."))
        if total(SALES) != taxable - exempt:
            raise UserError(
                self.env._("Sales bases must match taxable turnover less exemptions.")
            )
        if "070" not in amounts and (total("065") or total("071")):
            raise UserError(self.env._("KZ065 and KZ071 require KZ070."))
        if total("071") > total("070"):
            raise UserError(self.env._("KZ071 may not exceed KZ070."))
        if total(ACQUISITIONS) != total("070") - total("071"):
            raise UserError(self.env._("Acquisition bases must equal KZ070 - KZ071."))
        for credit, due in zip("066 082 087 089".split(), TAX_DUE.split(), strict=True):
            if total(credit) and (not total(due) or total(credit) > total(due)):
                raise UserError(
                    self.env._(
                        "KZ%(credit)s requires KZ%(due)s and may not exceed it.",
                        credit=credit,
                        due=due,
                    )
                )
        if bool(total("020")) != bool(self.exemption_code):
            raise UserError(self.env._("Enter VST and KZ020 together."))
        if self.exemption_code and not re.fullmatch(
            "[0-9][0-9A-Za-z]{0,3}", self.exemption_code
        ):
            raise UserError(self.env._("Enter a valid VST exemption reference."))
        if (self.has_submission or self.is_correction) and self.apply_credit:
            raise UserError(self.env._("ARE is unavailable for VAT corrections."))
        if self.date_from < NEW_SCHEMA and (total("124") or total("125")):
            raise UserError(self.env._("KZ124 and KZ125 apply from July 2026."))

    def _append_statement_xml(self, declaration, lines):
        amounts = {line["code"][2:]: line["amount"] for line in lines}
        self._check_u30(amounts)
        options = {
            "VST": self.exemption_code,
            "ARE": self.apply_credit and "J",
            "REPO": self.send_receipts and "J",
        }

        def group(name, numbers):
            block = etree.Element(name)
            for number in numbers.split():
                if options.get(number):
                    xml_element(block, number, options[number])
                elif number in amounts and (
                    amounts[number] or number in {"000", "070"}
                ):
                    xml_element(block, f"KZ{number}", f"{amounts[number]:.2f}", "kz")
            return block

        sales = group("LIEFERUNGEN_LEISTUNGEN_EIGENVERBRAUCH", "000 001 021")
        acquisitions = group("INNERGEMEINSCHAFTLICHE_ERWERBE", "070 071")
        for parent, block in (
            (sales, group("STEUERFREI", EXEMPT.replace("020", "VST 020"))),
            (sales, group("VERSTEUERT", f"{SALES} 056 {TAX_DUE}")),
            (acquisitions, group("VERSTEUERT_IGE", f"{ACQUISITIONS} 076 077")),
            (declaration, sales),
            (declaration, acquisitions),
            (declaration, group("VORSTEUER", f"{INPUT} ARE REPO")),
        ):
            if len(block):
                parent.append(block)

    def _check_export_period(self, today):
        if self.date_to >= today.replace(day=1):
            raise UserError(self.env._("The current reporting period is still open."))
        if self.kind == "u30" and self.date_from.year < max(2022, today.year - 5):
            raise UserError(self.env._("The VAT period is outside the filing years."))

    def _xml_format(self):
        version = "07_2026" if self.date_from >= NEW_SCHEMA else "01_2022"
        return "U30", "iso-8859-1", f"{SCHEMA_PREFIX}{version}.xsd"

    def _build_xml(self, lines):
        self.ensure_one()
        now = (
            fields.Datetime.now()
            .replace(tzinfo=ZoneInfo("UTC"))
            .astimezone(ZoneInfo("Europe/Vienna"))
        )
        self._check_export_period(now.date())
        form, encoding, path = self._xml_format()
        company = self.company_id
        if not company.l10n_at_fastnr:
            raise UserError(self.env._("Set the FinanzOnline tax number in Settings."))
        root = etree.Element("ERKLAERUNGS_UEBERMITTLUNG")
        info = etree.SubElement(root, "INFO_DATEN")
        xml_element(info, "ART_IDENTIFIKATIONSBEGRIFF", "FASTNR")
        submitter = company.l10n_at_submitter_fastnr or company.l10n_at_fastnr
        xml_element(info, "IDENTIFIKATIONSBEGRIFF", submitter)
        xml_element(info, "PAKET_NR", self.package_number)
        xml_element(info, "DATUM_ERSTELLUNG", now.date().isoformat(), "datum")
        xml_element(info, "UHRZEIT_ERSTELLUNG", now.strftime("%H:%M:%S"), "uhrzeit")
        xml_element(info, "ANZAHL_ERKLAERUNGEN", 1)
        declaration = etree.SubElement(root, "ERKLAERUNG", art=form)
        xml_element(declaration, "SATZNR", self.record_number)
        general = etree.SubElement(declaration, "ALLGEMEINE_DATEN")
        xml_element(general, "ANBRINGEN", form)
        xml_element(general, "ZRVON", self.date_from.strftime("%Y-%m"), "jahrmonat")
        xml_element(general, "ZRBIS", self.date_to.strftime("%Y-%m"), "jahrmonat")
        xml_element(general, "FASTNR", company.l10n_at_fastnr)
        try:
            if company.l10n_at_customer_info:
                company.l10n_at_customer_info.encode(encoding)
                xml_element(general, "KUNDENINFO", company.l10n_at_customer_info)
            self._append_statement_xml(declaration, lines)
        except ValueError as error:
            raise UserError(
                self.env._("A statement field contains unsupported characters.")
            ) from error
        payload = etree.tostring(root, encoding=encoding, xml_declaration=True)
        with file_open(path, "rb") as schema_file:
            schema = etree.XMLSchema(etree.parse(schema_file))
        try:
            schema.assertValid(etree.fromstring(payload))
        except etree.DocumentInvalid as error:
            detail = error.error_log.last_error.message
            raise UserError(
                self.env._("FinanzOnline XML validation failed: %s", detail)
            ) from error
        return payload

    def action_complete(self):
        self.ensure_one()
        self.check_access("write")
        if self.state != "draft":
            raise UserError(self.env._("Only draft statements can be completed."))
        self._check_company_configuration()
        self._check_overlapping_period()
        is_u30 = self.kind == "u30"
        if is_u30:
            lines, details, settlement = self._get_u30_data(with_details=True)
            self._check_tax_detail_totals(lines, details)
        else:
            lines = self._get_statement_lines()
        payload = self._build_xml(lines)
        with self.env.cr.savepoint():
            values = {"state": "done", "xml_file": base64.b64encode(payload)}
            if is_u30:
                values.update(
                    detail_date=self._tax_detail_today(), settlement_snapshot=settlement
                )
            super().write(values)
            self.env["l10n.at.tax.statement.line"].sudo().create(
                [dict(line, statement_id=self.id) for line in lines]
            )
            if is_u30:
                self.env["l10n.at.tax.statement.detail"].sudo().create(
                    [dict(detail, statement_id=self.id) for detail in details]
                )
                pdf = self._render_tax_detail_pdf()
                super().write(
                    {
                        "detail_file": base64.b64encode(pdf),
                        "detail_filename": self._tax_detail_filename(),
                    }
                )
        return True

    def _check_overlapping_period(self):
        # Serialize completions in the same company, including under repeatable read.
        # Updating the row makes a concurrent transaction retry with a fresh snapshot.
        self.env.cr.execute(
            "UPDATE res_company SET write_date = write_date WHERE id = %s",
            [self.company_id.id],
        )
        if self.sudo().search_count(
            [
                ("id", "!=", self.id),
                ("company_id", "=", self.company_id.id),
                ("kind", "=", self.kind),
                ("date_from", "<=", self.date_to),
                ("date_to", ">=", self.date_from),
                "|",
                ("state", "=", "done"),
                ("has_submission", "=", True),
            ],
            limit=1,
        ):
            raise UserError(
                self.env._("This period overlaps a completed or submitted statement.")
            )

    def action_mark_submitted(self):
        self.ensure_one()
        self.check_access("write")
        if self.state != "done" or not self.xml_file:
            raise UserError(
                self.env._("Complete the statement before marking it as submitted.")
            )
        super().write({"has_submission": True, "is_submitted": True})
        return True

    def action_reopen(self):
        self.ensure_one()
        self.check_access("write")
        if self.kind == "u30":
            self._lock_settlement()
        if self.state == "done":
            values = {"state": "draft", "xml_file": False, "is_submitted": False}
            if self.kind == "u30":
                values.update(self._completion_reset_values())
            if self.has_submission:
                values.update(is_correction=True, apply_credit=False)
            with self.env.cr.savepoint():
                if self.kind == "u30" and self.settlement_move_id:
                    self._reverse_settlement_move()
                super().write(values)
                self.line_ids.sudo().unlink()
                if self.kind == "u30":
                    self.detail_ids.sudo().unlink()
        return True

    def action_book_settlement(self):
        self.ensure_one()
        self.check_access("write")
        if self.kind == "u30":
            self._lock_settlement()
        if self.kind != "u30" or self.state != "done" or not self.settlement_snapshot:
            raise UserError(
                self.env._("Complete a VAT statement before booking its settlement.")
            )
        if self.settlement_move_id:
            raise UserError(
                self.env._("This VAT statement already has a settlement entry.")
            )
        with self.env.cr.savepoint():
            move = self._create_settlement_move()
            super().write({"settlement_move_id": move.id})
            self._post_settlement_note(move)
        return self.action_view_settlement()

    def action_download(self):
        self.ensure_one()
        self.check_access("read")
        if self.state != "done" or not self.xml_file:
            raise UserError(self.env._("Complete the statement before downloading it."))
        form, _encoding, _schema = self._xml_format()
        filename = f"{form}-{self.date_from}-{self.date_to}.xml"
        url = f"/web/content/{self._name}/{self.id}/xml_file/{filename}"
        return {
            "type": "ir.actions.act_url",
            "url": f"{url}?download=true",
            "target": "download",
        }

    def _check_tax_detail_totals(self, lines, details):
        expected = {
            line["code"]: line["amount"]
            for line in lines
            if line["code"][2:] not in SUMMARY_NUMBERS
        }
        totals = defaultdict(Decimal)
        for detail in details:
            code = detail["code"]
            column = "tax_amount" if code[2:] in TAX_NUMBERS else "base_amount"
            totals[code] += Decimal(str(detail[column] or 0))
        for code in dict.fromkeys([*expected, *totals]):
            detail_amount = round_amount(totals[code], "0.01")
            statement_amount = round_amount(expected.get(code, 0), "0.01")
            if detail_amount != statement_amount:
                raise UserError(
                    self.env._(
                        "The tax detail total for %(code)s (%(detail)s) differs from "
                        "the VAT statement amount (%(statement)s).",
                        code=code,
                        detail=detail_amount,
                        statement=statement_amount,
                    )
                )

    def _tax_detail_today(self):
        return fields.Date.context_today(self.with_context(tz="Europe/Vienna"))

    def _tax_statement_file_period(self):
        if self.period == "quarter":
            return f"{self.date_from.year}-Q{(self.date_from.month - 1) // 3 + 1}"
        return self.date_from.strftime("%Y-%m")

    def _tax_detail_filename(self):
        return f"ESN-U30-{self._tax_statement_file_period()}.pdf"

    def _render_tax_detail_pdf(self):
        pdf, output_format = self.env["ir.actions.report"]._render_qweb_pdf(
            DETAIL_REPORT, res_ids=self.ids
        )
        if output_format == "html" and (config["test_enable"] or config["test_file"]):
            return pdf
        if output_format != "pdf" or not pdf.startswith(b"%PDF-"):
            raise UserError(
                self.env._("The tax detail report could not be rendered as a PDF.")
            )
        return pdf

    def action_print(self):
        self.check_access("read")
        kinds = set(self.mapped("kind"))
        if len(kinds) > 1:
            raise UserError(self.env._("Select statements of the same type to print."))
        if kinds == {"u30"}:
            if len(self) == 1 and self.detail_filename:
                return self.action_download_detail()
            if not all(
                statement.state == "done" and not statement.detail_date
                for statement in self
            ):
                return self.env.ref(DETAIL_REPORT).report_action(self, config=False)
        return self.env.ref(
            "l10n_at_tax_statement.action_tax_statement_legacy_report"
        ).report_action(self)

    def action_download_detail(self):
        self.ensure_one()
        self.check_access("read")
        if (
            self.kind != "u30"
            or self.state != "done"
            or not self.with_context(bin_size=True).detail_file
        ):
            raise UserError(
                self.env._("Complete the VAT statement to download its tax detail PDF.")
            )
        url = f"/web/content/{self._name}/{self.id}/detail_file/{self.detail_filename}"
        return {
            "type": "ir.actions.act_url",
            "url": f"{url}?download=true",
            "target": "download",
        }


class TaxStatementLine(models.Model):
    _name = "l10n.at.tax.statement.line"
    _description = "Austrian Tax Statement Line"
    _rec_name = "code"

    statement_id = fields.Many2one(
        "l10n.at.tax.statement", required=True, ondelete="cascade", index=True
    )
    currency_id = fields.Many2one(related="statement_id.currency_id")
    code = fields.Char(string="Tax Code", required=True)
    amount = fields.Monetary(required=True)
    move_line_ids = fields.Many2many("account.move.line", string="Journal Items")

    def action_journal_items(self):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Journal Items"),
            "res_model": "account.move.line",
            "view_mode": "list,form",
            "views": [(False, "list"), (False, "form")],
            "domain": [("id", "in", self.move_line_ids.ids)],
            "context": {"create": False},
        }
