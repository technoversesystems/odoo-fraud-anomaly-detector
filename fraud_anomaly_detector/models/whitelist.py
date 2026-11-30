from odoo import _, api, fields, models


class FadWhitelist(models.Model):
    _name = 'fad.whitelist'
    _description = 'Fraud Detector Exception'
    _order = 'id desc'

    partner_id = fields.Many2one('res.partner', required=True, index=True, ondelete='cascade')
    rule_id = fields.Many2one('fad.rule', help='Empty = ignore this partner for every rule', ondelete='cascade')
    reason = fields.Char(required=True)
    date_to = fields.Date('Valid Until', help='Empty = no end date')
    user_id = fields.Many2one('res.users', 'Added By', default=lambda s: s.env.user, readonly=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)

    @api.model
    def _is_listed(self, rule, company, partners):
        if not partners:
            return False
        today = fields.Date.today()
        return bool(self.sudo().search_count([
            ('company_id', '=', company.id), ('partner_id', 'in', partners.commercial_partner_id.ids),
            '|', ('rule_id', '=', False), ('rule_id', '=', rule.id),
            '|', ('date_to', '=', False), ('date_to', '>=', today)]))


class FadAlert(models.Model):
    _inherit = 'fad.alert'

    @api.model
    def _fad_create(self, rule, company, fingerprint, vals):
        cmd = vals.get('partner_ids') or []
        ids = cmd[0][2] if cmd and cmd[0][0] == 6 else []
        partners = self.env['res.partner'].browse(ids)
        if partners and all(self.env['fad.whitelist']._is_listed(rule, company, p) for p in partners):
            return self.browse()
        return super()._fad_create(rule, company, fingerprint, vals)

    def action_whitelist(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Add Exception'), 'res_model': 'fad.whitelist',
            'view_mode': 'form', 'target': 'new',
            'context': {'default_partner_id': self.main_partner_id.id, 'default_rule_id': self.rule_id.id,
                        'default_company_id': self.company_id.id, 'fad_alert_id': self.id},
        }


class FadWhitelistClose(models.Model):
    _inherit = 'fad.whitelist'

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        alert = self.env['fad.alert'].browse(self.env.context.get('fad_alert_id'))
        if alert.exists():
            alert.write({'state': 'false', 'reviewer_id': self.env.user.id,
                         'note': (alert.note or '') + _('\nException added: %s', recs[:1].reason)})
        return recs
