# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from collections import defaultdict

from odoo.addons.mis_builder.models.accounting_none import AccountingNone

from .profit_loss import APPROPRIATION_POSITIONS, PROFIT_TYPES

PARTNER_TYPES = {"asset_receivable", "liability_payable"}

# Leaf tags from l10n_at. PCVIII3 is the general position and can be present
# alongside a "davon" tag on the same account.
BALANCE_TAGS = frozenset(
    "AAI1 AAI2 AAI3 AAII1 AAII2 AAII3 AAII4 AAIII1 AAIII2 AAIII3 AAIII4 AAIII5 AAIII6 "
    "ABI1 ABI2 ABI3 ABI4 ABI5 ABII1 ABII2 ABII3 ABII4 ABIII1 ABIII2 ABIV AC AD "
    "PAI PAII1 PAII2 PAIII1 PAIII2 PAIII3 PAIV PBI PBII PBIII PBIV "
    "PCI PCII PCIII PCIV PCV PCVI PCVII PCVIII1 PCVIII2 PCVIII3 PCVIII4 PD".split()
)
TAX_ASSET_PREFIXES = ("244", "250", "251", "252")


class UgbBalance:
    def __init__(self, company, date_to):
        self.company = company.with_company(company)
        self.env = self.company.env
        self.currency = company.currency_id
        self.date_to = date_to

    def compute(self):
        accounts = self.env["account.account"]
        accounts = accounts.search(accounts._check_company_domain(self.company))
        lines = self.env["account.move.line"]
        domain = [
            ("company_id", "=", self.company.id),
            ("parent_state", "=", "posted"),
            ("date", "<=", self.date_to),
            ("account_id", "in", accounts.ids),
        ]
        partner_accounts = accounts.filtered(
            lambda account: account.account_type in PARTNER_TYPES
        )
        balances = lines._read_group(
            [*domain, ("account_id", "not in", partner_accounts.ids)],
            ["account_id"],
            ["balance:sum"],
        )
        partner_balances = lines._read_group(
            [*domain, ("account_id", "in", partner_accounts.ids)],
            ["account_id", "partner_id"],
            ["balance:sum"],
        )
        balances += [
            (account, balance) for account, _partner, balance in partner_balances
        ]

        tags = self._balance_tags()
        sections = {account.id: self._section(account, tags) for account in accounts}
        amounts = defaultdict(float)
        details = defaultdict(lambda: defaultdict(float))

        def add(position, amount, account):
            amounts[position] += amount
            details[position][account.id] += amount

        for account, balance in balances:
            if self.currency.is_zero(balance):
                continue
            code = account.code or ""
            section = self._presented_section(account, sections[account.id], balance)
            if section == "unassigned":
                add(
                    "unassigned_debit" if balance > 0 else "unassigned_credit",
                    abs(balance),
                    account,
                )
            else:
                add(section, -balance if section.startswith("P") else balance, account)
                if section == "PAIV" and code.startswith("9390"):
                    add("profit_forward", -balance, account)

        profit_accounts = accounts.filtered(
            lambda account: account.account_type in PROFIT_TYPES
        )
        start = self.company.compute_fiscalyear_dates(self.date_to)["date_from"]
        profit_domain = [*domain, ("account_id", "in", profit_accounts.ids)]
        [(before_year,)] = lines._read_group(
            [*profit_domain, ("date", "<", start)],
            [],
            ["balance:sum"],
        )
        [(current_year,)] = lines._read_group(
            [
                *profit_domain,
                ("date", ">=", start),
                (
                    "account_id",
                    "not in",
                    profit_accounts.filtered(
                        lambda account: account.l10n_at_ugb_profit_loss_position
                        in APPROPRIATION_POSITIONS
                    ).ids,
                ),
            ],
            [],
            ["balance:sum"],
        )
        amounts["profit_forward"] -= before_year or 0.0
        amounts["year_result"] = -(current_year or 0.0)
        return {
            "amounts": defaultdict(
                lambda: AccountingNone,
                {
                    position: self.currency.round(amount)
                    for position, amount in amounts.items()
                    if not self.currency.is_zero(amount)
                },
            ),
            "details": details,
        }

    def _balance_tags(self):
        tags = {}
        for section in sorted(BALANCE_TAGS):
            tag = self.env.ref(
                f"l10n_at.account_tag_l10n_at_{section}", raise_if_not_found=False
            )
            if tag:
                tags[tag.id] = section
        return tags

    @staticmethod
    def _section(account, tags):
        code = account.code or ""
        matches = {tags[tag_id] for tag_id in account.tag_ids.ids if tag_id in tags}
        if code == "2980" and matches == {"AC"}:
            return "AD"
        if matches & {"PCVIII1", "PCVIII2"}:
            matches.discard("PCVIII3")
        if matches:
            return matches.pop() if len(matches) == 1 else "unassigned"

        kind = account.account_type
        if kind in PROFIT_TYPES or kind == "equity_unaffected":
            return "PAIV"
        if kind == "off_balance":
            return "unassigned"
        if kind == "equity":
            return UgbBalance._equity_section(code)
        if kind == "asset_cash":
            return "ABIV"
        if kind == "liability_credit_card":
            return "PCII"
        if kind.startswith("asset_"):
            return UgbBalance._asset_section(code, kind)
        if kind.startswith("liability_"):
            return UgbBalance._liability_section(code, kind)
        return "unassigned"

    @staticmethod
    def _equity_section(code):
        # Reserves follow UGB § 224 (3) and the Austrian standard chart: capital
        # reserves 920x bound and 924x unbound; revenue reserves 930x statutory,
        # 933x under the articles and the remaining 931x-934x other reserves.
        if code.startswith(("90", "91")):
            return "PAI"
        if code.startswith("92"):
            return "PAII2" if code.startswith("924") else "PAII1"
        if code.startswith(("930", "931", "932", "933", "934")):
            return {"930": "PAIII1", "933": "PAIII2"}.get(code[:3], "PAIII3")
        return "unassigned" if code == "9990" else "PAIV"

    @staticmethod
    def _asset_section(code, kind):
        if code.startswith("29"):
            return "AD" if code.startswith("298") else "AC"
        for prefixes, section in (
            (("015",), "AAI2"),
            (("018",), "AAI3"),
            (("01",), "AAI1"),
            (("02", "03"), "AAII1"),
            (("04", "05"), "AAII2"),
            (("06",), "AAII3"),
            (("07",), "AAII4"),
            (("080",), "AAIII1"),
            (("084",), "AAIII2"),
            (("081", "082", "083"), "AAIII3"),
            (("085",), "AAIII4"),
            (("086",), "AAIII6"),
            (("08", "09"), "AAIII5"),
            (("10", "11", "12"), "ABI1"),
            (("13",), "ABI2"),
            (("14", "15", "16"), "ABI3"),
            (("17",), "ABI4"),
            (("18",), "ABI5"),
            (("20", "21"), "ABII1"),
            (("220", "223", "224"), "ABII2"),
            (("226", "228", "2290"), "ABII3"),
            (("261",), "ABIII1"),
            (("26",), "ABIII2"),
        ):
            if code.startswith(prefixes):
                return section
        return {
            "asset_receivable": "ABII1",
            "asset_fixed": "AAII_other",
            "asset_non_current": "noncurrent_unclassified",
        }.get(kind, "ABII4")

    @staticmethod
    def _liability_section(code, kind):
        for prefixes, section in (
            (("300",), "PBI"),
            (("301",), "PBII"),
            (("302", "303"), "PBIII"),
            (("30",), "PBIV"),
            (("310",), "PCI"),
            (("31",), "PCII"),
            (("32",), "PCIII"),
            (("33",), "PCIV"),
            (("35",), "PCVIII1"),
            (("360",), "PCVIII2"),
            (("39",), "PD"),
        ):
            if code.startswith(prefixes):
                return section
        return "PCIV" if kind == "liability_payable" else "PCVIII3"

    @staticmethod
    def _presented_section(account, section, balance):
        code = account.code or ""
        if balance > 0 and section.startswith("PC"):
            return {"PCVI": "ABII2", "PCVII": "ABII3"}.get(section, "ABII4")
        if balance < 0:
            if section == "ABIV" and account.account_type == "asset_cash":
                return "PCII"
            if (
                section in {"ABII1", "ABII2", "ABII3"}
                and account.account_type == "asset_receivable"
            ):
                return {"ABII2": "PCVI", "ABII3": "PCVII"}.get(section, "PCVIII3")
            if section == "ABII4" and not code.startswith(("248", "249")):
                return "PCVIII1" if code.startswith(TAX_ASSET_PREFIXES) else "PCVIII3"
        return section
