from . import models
from .models.res_partner import EBINTERFACE_FORMAT


def uninstall_hook(env):
    # The helper of Odoo removes the value of one company per partner only.
    env.cr.execute(
        """
        UPDATE res_partner
           SET invoice_edi_format_store = (
                SELECT jsonb_object_agg(key, value)
                  FROM jsonb_each(invoice_edi_format_store)
                 WHERE value <> to_jsonb(%s::text))
         WHERE invoice_edi_format_store::text LIKE %s
        """,
        [EBINTERFACE_FORMAT, f"%{EBINTERFACE_FORMAT}%"],
    )
    env["res.partner"].invalidate_model(["invoice_edi_format_store"])
