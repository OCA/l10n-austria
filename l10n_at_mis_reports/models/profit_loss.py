# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

PROFIT_TYPES = (
    "income",
    "income_other",
    "expense",
    "expense_direct_cost",
    "expense_depreciation",
)

UGB_TAG_POSITIONS = {
    "EBIT1": "umsatz",
    "EBIT2": "bestand",
    "EBIT3": "eigenleistungen",
    "EBIT4": "sonstige_ertraege_uebrige",
    "EBIT4I": "anlageertraege",
    "EBIT4II": "rueckstellungsaufloesung",
    "EBIT4III": "sonstige_ertraege_uebrige",
    "EBIT5I": "material",
    "EBIT5II": "bezogene_leistungen",
    "EBIT6I": "loehne_gehaelter",
    "EBIT6II": "sozialaufwand_uebrige",
    "EBIT7I": "afa_anlage",
    "EBIT7II": "afa_umlauf",
    "EBIT8": "sonstige_aufwendungen_uebrige",
    "FIN10": "beteiligungsertraege_uebrige",
    "FIN11": "wertpapierertraege_uebrige",
    "FIN12": "zinsertraege_uebrige",
    "FIN13": "finanzabgang_zuschreibung",
    "FIN14": "finanzaufwendungen_uebrige",
    "FIN15": "zinsaufwendungen_uebrige",
    "TAX": "ertragsteuern",
    "MTAX": "sonstige_steuern",
}

# The supplied chart uses these public external-code tags for entries that
# require a finer classification than their EBIT/FIN/RL tag.
UGB_EXTERNAL_TAG_POSITIONS = {
    "4860": "sonstige_ertraege_uebrige",
    "7100": "betriebliche_steuern",
    "8030": "beteiligungsertraege_uebrige",
    "8140": "finanzaufwendungen_uebrige",
    "8150": "finanzaufwendungen_uebrige",
    "8160": "finanzaufwendungen_uebrige",
    "8170": "finanzabgang_zuschreibung",
    "8171": "finanzaufwendungen_uebrige",
    "8180": "finanzabgang_zuschreibung",
    "8181": "finanzaufwendungen_uebrige",
    "8190": "finanzabgang_zuschreibung",
    "8191": "finanzaufwendungen_uebrige",
    "8200": "finanzabgang_zuschreibung",
    "8205": "finanzabgang_zuschreibung",
    "8206": "finanzabgang_zuschreibung",
    "8210": "finanzabgang_zuschreibung",
    "8211": "finanzabgang_zuschreibung",
    "8230": "finanzaufwendungen_uebrige",
}

# EKR fallback for accounts without Austrian tags. Class 4 separates
# sales (40–44), inventories (45 up to the 458 block), own work capitalised
# (458–459), disposals/appreciation (46), provision releases (47) and
# other operating income (48–49). Class 8 separates investment income
# (800–804, 805–809, 810–813), disposal/appreciation (814–821) and related
# expenses (822–827), interest expense (828–839) and income taxes (85).
# Legacy extraordinary income/expense (84) is allocated by account type.
# Legacy untaxed reserves (86), reserve releases (87) and appropriations
# (88) are presented after the annual result. Result transfers (89) go
# into the financial result by account type if specific tags are absent.
# For published Core numbers, apply the documented gain/loss pairing
# within 814–821. Private charts can explicitly mark unpaired proceeds.
UGB_RANGES = {
    "umsatz": (("4000", "4499"),),
    "bestand": (("4500", "4579"),),
    "eigenleistungen": (("4580", "4599"),),
    "anlageertraege": (("4600", "4699"),),
    "rueckstellungsaufloesung": (("4700", "4799"),),
    "sonstige_ertraege_uebrige": (("4800", "4999"),),
    "material": (("5000", "5809"), ("5820", "5999")),
    "bezogene_leistungen": (("5810", "5819"),),
    "loehne_gehaelter": (("6000", "6399"),),
    "sozialaufwand_uebrige": (("6400", "6999"),),
    "afa_anlage": (("7000", "7089"),),
    "afa_umlauf": (("7090", "7099"),),
    "betriebliche_steuern": (("7100", "7199"),),
    "sonstige_aufwendungen_uebrige": (("7200", "7999"),),
    "beteiligungsertraege_uebrige": (("8000", "8049"),),
    "wertpapierertraege_uebrige": (("8050", "8099"),),
    "zinsertraege_uebrige": (("8100", "8139"),),
    "finanzabgang_zuschreibung": (("8140", "8219"),),
    "finanzaufwendungen_uebrige": (("8220", "8279"),),
    "zinsaufwendungen_uebrige": (("8280", "8399"),),
    "ausserordentlich": (("8400", "8499"),),
    "ertragsteuern": (("8500", "8599"),),
    "aufloesung_kapitalruecklagen": (("8700", "8749"),),
    "aufloesung_gewinnruecklagen": (("8600", "8609"), ("8750", "8799")),
    "zuweisung_gewinnruecklagen": (("8610", "8699"), ("8800", "8899")),
    "ergebnisabfuehrung": (("8900", "8999"),),
}

UGB_APPROPRIATION_TAGS = {
    "RCR": "aufloesung_kapitalruecklagen",
    "RRR": "aufloesung_gewinnruecklagen",
    "ARR": "zuweisung_gewinnruecklagen",
}
APPROPRIATION_POSITIONS = tuple(UGB_APPROPRIATION_TAGS.values())
UGB_POSITIONS = tuple(
    dict.fromkeys(
        (
            *UGB_TAG_POSITIONS.values(),
            *UGB_EXTERNAL_TAG_POSITIONS.values(),
            "altersversorgung",
            "beteiligungsertraege_verbundene",
            "wertpapierertraege_verbundene",
            "zinsertraege_verbundene",
            "finanzabschreibungen",
            "finanzaufwendungen_verbundene",
            "zinsaufwendungen_verbundene",
            *UGB_APPROPRIATION_TAGS.values(),
        )
    )
)


def position_from_ranges(code, ranges):
    return next(
        (
            position
            for position, limits in ranges.items()
            if any(low <= code <= high for low, high in limits)
        ),
        False,
    )


def ugb_position_from_ranges(code, account_type):
    # A subaccount keeps the classification of its four-digit EKR prefix.
    if code[:4].isdigit():
        code = code[:4]
    position = position_from_ranges(code, UGB_RANGES)
    income = account_type in ("income", "income_other")
    if position == "finanzabgang_zuschreibung":
        return UGB_EXTERNAL_TAG_POSITIONS.get(code, position)
    if position == "ausserordentlich":
        return (
            "sonstige_ertraege_uebrige" if income else "sonstige_aufwendungen_uebrige"
        )
    if position == "ergebnisabfuehrung":
        if code == "8901":  # Core loss assumption account, even if typed income_other.
            return "finanzaufwendungen_uebrige"
        return (
            "beteiligungsertraege_uebrige" if income else "finanzaufwendungen_uebrige"
        )
    if code == "8350":  # Core unused supplier discount, tagged FIN12.
        return "zinsertraege_uebrige"
    if (
        position == "finanzaufwendungen_uebrige"
        and account_type == "expense_depreciation"
    ):
        return "finanzabschreibungen"
    return position


def position_from_tags(account_tags, positions):
    matches = {positions[tag] for tag in account_tags if tag in positions}
    if len(matches) > 1:
        return "mehrfach"
    return next(iter(matches), False)


class AccountAccount(models.Model):
    _inherit = "account.account"

    l10n_at_ugb_balance_sheet_profit = fields.Boolean(
        string="UGB Balance Sheet Profit Account",
        compute="_compute_l10n_at_ugb_balance_sheet_profit",
        search="_search_l10n_at_ugb_balance_sheet_profit",
    )

    @api.depends("code", "account_type", "tag_ids")
    @api.depends_context("company")
    def _compute_l10n_at_ugb_balance_sheet_profit(self):
        from .ugb_balance import UgbBalance

        tags = UgbBalance(self.env.company, None)._balance_tags()
        for account in self:
            account.l10n_at_ugb_balance_sheet_profit = (
                UgbBalance._section(account, tags) == "PAIV"
            )

    @api.model
    def _search_l10n_at_ugb_balance_sheet_profit(self, operator, value):
        return self._search_l10n_at_profit_loss_position(
            "l10n_at_ugb_balance_sheet_profit", operator, value
        )

    l10n_at_ugb_profit_loss_position = fields.Char(
        string="UGB Profit and Loss Position",
        compute="_compute_l10n_at_ugb_profit_loss_position",
        search="_search_l10n_at_ugb_profit_loss_position",
    )

    @api.model
    def _search(self, domain, *args, **kwargs):
        if self.env.context.get("l10n_at_ugb_hierarchical_accounts"):
            # MIS Builder adds an exact company leaf before resolving account domains.
            domain = [
                leaf
                for term in domain
                for leaf in (
                    self._check_company_domain(self.env["res.company"].browse(term[2]))
                    if isinstance(term, list | tuple)
                    and tuple(term) == ("company_ids", "=", self.env.company.id)
                    else [term]
                )
            ]
        return super()._search(domain, *args, **kwargs)

    @api.model
    def _l10n_at_position_tag_ids(self, positions, prefix):
        result = {}
        for key, position in positions.items():
            tag = self.env.ref(f"{prefix}{key}", raise_if_not_found=False)
            if tag:
                result[tag.id] = position
        return result

    @api.model
    def _l10n_at_ugb_position_tag_ids(self):
        return self._l10n_at_position_tag_ids(
            {position: position for position in UGB_POSITIONS},
            "l10n_at_mis_reports.ugb_profit_loss_tag_",
        )

    @api.depends("code", "account_type", "tag_ids")
    @api.depends_context("company")
    def _compute_l10n_at_ugb_profit_loss_position(self):
        ugb = self._l10n_at_ugb_position_tag_ids()
        core = self._l10n_at_position_tag_ids(
            UGB_TAG_POSITIONS, "l10n_at.account_tag_l10n_at_"
        )
        external = self._l10n_at_position_tag_ids(
            UGB_EXTERNAL_TAG_POSITIONS, "l10n_at.account_tag_external_code_"
        )
        appropriation = self._l10n_at_position_tag_ids(
            UGB_APPROPRIATION_TAGS, "l10n_at.account_tag_l10n_at_"
        )
        core.update(appropriation)
        for account in self:
            tags = account.tag_ids.ids
            code = account.code or ""
            explicit = position_from_tags(tags, ugb)
            if account.account_type in PROFIT_TYPES:
                account.l10n_at_ugb_profit_loss_position = (
                    explicit
                    or position_from_tags(tags, external)
                    or position_from_tags(tags, core)
                    or ugb_position_from_ranges(code, account.account_type)
                    or "nicht_zugeordnet"
                )
            elif account.account_type == "equity":
                position = (
                    explicit
                    or position_from_tags(tags, appropriation)
                    or ugb_position_from_ranges(code, "equity")
                )
                account.l10n_at_ugb_profit_loss_position = (
                    position if position in APPROPRIATION_POSITIONS else False
                )
            else:
                account.l10n_at_ugb_profit_loss_position = False

    @api.model
    def _search_l10n_at_ugb_profit_loss_position(self, operator, value):
        return self._search_l10n_at_profit_loss_position(
            "l10n_at_ugb_profit_loss_position", operator, value
        )

    @api.model
    def _search_l10n_at_profit_loss_position(self, field, operator, value):
        if operator not in ("=", "in"):
            raise NotImplementedError(operator)
        values = (value,) if operator == "=" else value
        accounts = self.with_context(active_test=False).search(
            self._check_company_domain(self.env.company)
        )
        return [
            (
                "id",
                "in",
                accounts.filtered(lambda account: account[field] in values).ids,
            )
        ]

    @api.constrains("account_type", "tag_ids")
    def _check_l10n_at_ugb_profit_loss_tags(self):
        ugb = self._l10n_at_ugb_position_tag_ids()
        for account in self:
            position = position_from_tags(account.tag_ids.ids, ugb)
            if position == "mehrfach":
                raise ValidationError(
                    _(
                        "Account %(account)s has multiple mapping tags for the "
                        "same profit and loss statement.",
                        account=account.display_name,
                    )
                )
            if (
                position
                and account.account_type not in PROFIT_TYPES
                and not (
                    account.account_type == "equity"
                    and position in APPROPRIATION_POSITIONS
                )
            ):
                raise ValidationError(
                    _(
                        "Account %(account)s has a profit and loss tag that "
                        "does not match its account type.",
                        account=account.display_name,
                    )
                )
