# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Austrian MIS Reports",
    "summary": "Balance sheet and profit and loss statement under UGB",
    "version": "18.0.1.0.0",
    "category": "Accounting/Reporting",
    "license": "AGPL-3",
    "author": "ffriedolin, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-austria",
    "maintainers": ["ffriedolin"],
    "depends": ["mis_builder", "l10n_at"],
    "data": [
        "data/profit_loss_tags.xml",
        "data/mis_report_styles.xml",
        "data/mis_ugb_balance.xml",
        "data/mis_ugb_profit_loss.xml",
    ],
    "installable": True,
}
