# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from dateutil.easter import easter
from dateutil.relativedelta import relativedelta

from odoo import api, fields, models

from .tax_statement import round_amount

# Public holidays under the Feiertagsruhegesetz plus Good Friday and 24 December,
# the days on which § 108(3) BAO postpones the end of a deadline.
FIXED_CLOSED_DAYS = {
    (1, 1),
    (1, 6),
    (5, 1),
    (8, 15),
    (10, 26),
    (11, 1),
    (12, 8),
    (12, 24),
    (12, 25),
    (12, 26),
}
# Good Friday, Easter Monday, Ascension Day, Whit Monday and Corpus Christi.
EASTER_OFFSETS = {-2, 1, 39, 50, 60}
EC_SUPPLY_CODES = ("AT_017", "AT_018")
EC_SALES_LIST_GOODS = "AT_ZM_IGL"


def is_closed_day(day):
    if day.weekday() >= 5 or (day.month, day.day) in FIXED_CLOSED_DAYS:
        return True
    return (day - easter(day.year)).days in EASTER_OFFSETS


def postpone_deadline(day):
    """Return the last day of a deadline ending on ``day`` under § 108(3) BAO."""
    while is_closed_day(day):
        day += timedelta(days=1)
    return day


class TaxStatement(models.Model):
    _inherit = "l10n.at.tax.statement"

    due_date = fields.Date(
        compute="_compute_due_date",
        store=True,
        help="Statutory filing date, postponed to the next working day under "
        "§ 108(3) BAO. For a VAT statement, the VAT payable is due on the same day.",
    )
    draft_move_count = fields.Integer(
        string="Draft Entries", compute="_compute_review_hints"
    )
    untagged_income_count = fields.Integer(
        string="Revenue Items Without Tax Tag", compute="_compute_review_hints"
    )
    untagged_income_amount = fields.Monetary(
        string="Revenue Without Tax Tag", compute="_compute_review_hints"
    )
    ec_supply_amount = fields.Monetary(
        string="Intra-Community Supplies (KZ017, KZ018)",
        compute="_compute_review_hints",
    )
    ec_sales_list_amount = fields.Monetary(
        string="Goods Supplies for the EC Sales List",
        compute="_compute_review_hints",
    )
    has_ec_sales_list_difference = fields.Boolean(compute="_compute_review_hints")

    @api.depends("kind", "date_to")
    def _compute_due_date(self):
        for statement in self:
            deadline = statement.date_to and statement._statutory_deadline()
            statement.due_date = deadline and postpone_deadline(deadline)

    def _statutory_deadline(self):
        # § 21(1) UStG: the 15th day of the second month after the period.
        return self.date_to + relativedelta(months=2, day=15)

    @api.depends("kind", "state", "company_id", "date_from", "date_to")
    def _compute_review_hints(self):
        for statement in self:
            values = dict.fromkeys(
                (
                    "draft_move_count",
                    "untagged_income_count",
                    "untagged_income_amount",
                    "ec_supply_amount",
                    "ec_sales_list_amount",
                    "has_ec_sales_list_difference",
                ),
                0,
            )
            if (
                statement.kind == "u30"
                and statement.state == "draft"
                and statement.company_id
                and statement.date_to
            ):
                values["draft_move_count"] = self.env["account.move"].search_count(
                    statement._draft_move_domain()
                )
                untagged = self.env["account.move.line"].search(
                    statement._untagged_income_domain()
                )
                values["untagged_income_count"] = len(untagged)
                values["untagged_income_amount"] = -sum(untagged.mapped("balance"))
                supplies, goods, mismatched = statement._ec_supply_comparison()
                values.update(
                    ec_supply_amount=float(supplies),
                    ec_sales_list_amount=float(goods),
                    has_ec_sales_list_difference=bool(mismatched),
                )
            statement.update(values)

    def _draft_move_domain(self):
        return [
            ("company_id", "=", self.company_id.id),
            ("state", "=", "draft"),
            ("date", ">=", self.date_from),
            ("date", "<=", self.date_to),
        ]

    def _untagged_income_domain(self):
        domain = [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "=", "posted"),
            ("date", ">=", self.date_from),
            ("date", "<=", self.date_to),
            ("account_id.account_type", "=", "income"),
            ("tax_tag_ids", "=", False),
            # Cent differences written off when matching payments are not worth a hint.
            "|",
            ("balance", ">=", 1),
            ("balance", "<=", -1),
        ]
        if journal := self.company_id.currency_exchange_journal_id:
            domain.append(("journal_id", "!=", journal.id))
        return domain

    def _ec_supply_comparison(self):
        """Compare KZ017 and KZ018 with the goods supplies of the EC sales list.

        Odoo's Austrian taxes tag both on the same base, so a difference comes
        from journal items tagged for only one of them.
        """
        self = self.with_company(self.company_id)
        tags = self._get_statement_tags((), (*EC_SUPPLY_CODES, EC_SALES_LIST_GOODS))
        totals = defaultdict(Decimal)
        reports = defaultdict(set)
        for code, line, amount in self._tagged_amounts_for_tags(tags):
            report = "zm" if code == EC_SALES_LIST_GOODS else "u30"
            totals[report] += amount
            reports[line.id].add(report)
        mismatched = sorted(
            line_id for line_id, found in reports.items() if len(found) == 1
        )
        return (
            round_amount(totals["u30"], "0.01"),
            round_amount(totals["zm"], "0.01"),
            mismatched,
        )

    def _review_action(self, name, model, domain):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": name,
            "res_model": model,
            "view_mode": "list,form",
            "views": [(False, "list"), (False, "form")],
            "domain": domain,
            "context": {"create": False},
        }

    def action_view_draft_moves(self):
        return self._review_action(
            self.env._("Draft Entries"), "account.move", self._draft_move_domain()
        )

    def action_view_untagged_income(self):
        return self._review_action(
            self.env._("Revenue Without Tax Tag"),
            "account.move.line",
            self._untagged_income_domain(),
        )

    def action_view_ec_supply_difference(self):
        return self._review_action(
            self.env._("Intra-Community Supplies Tagged for One Report Only"),
            "account.move.line",
            [("id", "in", self._ec_supply_comparison()[2])],
        )
