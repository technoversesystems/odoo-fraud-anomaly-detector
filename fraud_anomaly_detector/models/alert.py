from odoo import api, fields, models

SEVERITY = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High')]


class FadAlert(models.Model):
    _name = 'fad.alert'
    _description = 'Suspicious Entry'
    _inherit = ['mail.thread']
    _order = 'score desc, id desc'

    name = fields.Char(required=True, tracking=True)
    rule_id = fields.Many2one('fad.rule', required=True, ondelete='cascade', index=True)
    rule_code = fields.Char(related='rule_id.code', store=True)
    severity = fields.Selection(SEVERITY, default='medium', tracking=True)
    score = fields.Integer(help='0-100, higher is more suspicious')
    state = fields.Selection([
        ('new', 'New'),
        ('review', 'Under Review'),
        ('confirmed', 'Confirmed Fraud / Error'),
        ('false', 'False Alarm'),
    ], default='new', required=True, tracking=True, index=True)
    details = fields.Text()
    fingerprint = fields.Char(required=True, index=True, copy=False,
                              help='Unique key so a scan never creates the same alert twice')
    res_model = fields.Char('Document Model')
    res_id = fields.Many2oneReference('Document ID', model_field='res_model')
    move_ids = fields.Many2many('account.move', string='Entries')
    partner_ids = fields.Many2many('res.partner', string='Partners')
    main_partner_id = fields.Many2one('res.partner', 'Main Partner', compute='_compute_main', store=True, index=True)
    user_id = fields.Many2one('res.users', 'Done By', compute='_compute_main', store=True, index=True,
                              help='User who created the document behind the alert')
    amount = fields.Monetary()
    currency_id = fields.Many2one('res.currency', default=lambda s: s.env.company.currency_id)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, index=True)
    reviewer_id = fields.Many2one('res.users', tracking=True)
    note = fields.Text('Review Note')

    _sql_constraints = [('fingerprint_uniq', 'unique(fingerprint, company_id)', 'This alert already exists.')]

    @api.depends('partner_ids', 'res_model', 'res_id')
    def _compute_main(self):
        for a in self:
            a.main_partner_id = a.partner_ids[:1]
            doc = None
            if a.res_model in self.env and a.res_id:
                doc = self.env[a.res_model].sudo().browse(a.res_id).exists()
            a.user_id = doc.create_uid if doc and doc._name != 'res.partner' else False

    def action_review(self):
        self.write({'state': 'review', 'reviewer_id': self.env.user.id})

    def action_confirm(self):
        self.write({'state': 'confirmed', 'reviewer_id': self.env.user.id})

    def action_false(self):
        self.write({'state': 'false', 'reviewer_id': self.env.user.id})

    def action_reset(self):
        self.write({'state': 'new'})

    def action_open_document(self):
        self.ensure_one()
        if len(self.move_ids) > 1:
            return {
                'type': 'ir.actions.act_window', 'name': self.name,
                'res_model': 'account.move', 'view_mode': 'list,form',
                'domain': [('id', 'in', self.move_ids.ids)],
            }
        if self.res_model and self.res_id:
            return {'type': 'ir.actions.act_window', 'res_model': self.res_model,
                    'res_id': self.res_id, 'view_mode': 'form'}
        return False

    @api.model
    def _fad_create(self, rule, company, fingerprint, vals):
        """Create an alert unless the same fingerprint exists. Returns the record or empty."""
        if self.search_count([('fingerprint', '=', fingerprint), ('company_id', '=', company.id)]):
            return self.browse()
        vals.update({'rule_id': rule.id, 'company_id': company.id,
                     'fingerprint': fingerprint, 'severity': vals.get('severity') or rule.severity})
        return self.create(vals)
