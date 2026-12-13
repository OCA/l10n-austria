# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "Austria - VAT Statement (U30)",
    "version": "18.0.1.0.0",
    "category": "Localization",
    "author": "ffriedolin, Odoo Community Association (OCA)",
    "website": "https://github.com/OCA/l10n-austria",
    "license": "AGPL-3",
    "maintainers": ["ffriedolin"],
    "depends": ["l10n_at"],
    "data": [
        "security/tax_statement.xml",
        "views/res_config_settings.xml",
        "views/tax_statement.xml",
        "views/tax_statement_report.xml",
        "views/tax_statement_form_report.xml",
    ],
    "installable": True,
}
