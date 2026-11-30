from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

OPEN = ('new', 'review', 'confirmed')


class ResCompany(models.Model):
    _inherit = 'res.company'

    fad_hold_payments = fields.Boolean('Hold Risky Payments', default=True)
    fad_hold_min_score = fields.Integer('Hold From Score', default=70)
    fad_digest = fields.Boolean('Email Digest to Managers', default=True)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    fad_hold_payments = fields.Boolean(related='company_id.fad_hold_payments', readonly=False)
    fad_hold_min_score = fields.Integer(related='company_id.fad_hold_min_score', readonly=False)
    fad_digest = fields.Boolean(related='company_id.fad_digest', readonly=False)


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    def _fad_blocking_alerts(self):
        self.ensure_one()
        company = self.company_id
        if not company.fad_hold_payments or self.payment_type != 'outbound' or not self.partner_id:
            return self.env['fad.alert']
        return self.env['fad.alert'].sudo().search([
            ('company_id', '=', company.id), ('state', 'in', OPEN),
            ('main_partner_id', '=', self.partner_id.commercial_partner_id.id),
            ('score', '>=', company.fad_hold_min_score)])

    def action_post(self):
        is_manager = self.env.user.has_group('fraud_anomaly_detector.group_fad_manager')
        for pay in self:
            alerts = pay._fad_blocking_alerts()
            if not alerts:
                continue
            if not is_manager:
                raise UserError(_(
                    'Payment to %(p)s is on hold: %(n)s open fraud alert(s), for example "%(a)s". '
                    'Ask a Fraud Detector manager to review the alerts or post the payment.',
                    p=pay.partner_id.display_name, n=len(alerts), a=alerts[0].name))
            pay.message_post(body=Markup('%s<ul>%s</ul>') % (
                _('Posted by a manager despite open fraud alerts:'),
                Markup('').join(Markup('<li>%s</li>') % escape(a.name) for a in alerts)))
        return super().action_post()


class FadAlert(models.Model):
    _inherit = 'fad.alert'

    digest_sent = fields.Boolean(copy=False, index=True)

    @api.model
    def _send_digest(self):
        """Mail every Fraud Detector manager the alerts found since the last digest, per company."""
        managers = self.env.ref('fraud_anomaly_detector.group_fad_manager').sudo().all_user_ids.filtered(
            lambda u: u.email and u.active and not u.share)
        for company in self.env['res.company'].search([('fad_digest', '=', True)]):
            alerts = self.sudo().search([('company_id', '=', company.id), ('digest_sent', '=', False),
                                         ('state', '=', 'new')], order='score desc')
            to = managers.filtered(lambda u: company in u.company_ids)
            if not alerts:
                continue
            if to:
                base = self.env['ir.config_parameter'].sudo().get_str('web.base.url')
                rows = Markup('').join(
                    Markup('<tr><td>%s</td><td><a href="%s/odoo/action-fraud_anomaly_detector.action_fad_alert/%s">%s</a></td>'
                           '<td>%s</td></tr>') % (a.score, base, a.id, a.name, a.rule_id.name)
                    for a in alerts[:50])
                body = Markup('<p>%s</p><table border="1" cellpadding="4" style="border-collapse:collapse">'
                              '<tr><th>%s</th><th>%s</th><th>%s</th></tr>%s</table>') % (
                    _('%(n)s new suspicious entries were found in %(c)s.', n=len(alerts), c=company.name),
                    _('Score'), _('Alert'), _('Rule'), rows)
                self.env['mail.mail'].sudo().create({
                    'subject': _('Fraud Detector: %(n)s new suspicious entries (%(c)s)', n=len(alerts), c=company.name),
                    'body_html': body, 'email_to': ','.join(to.mapped('email')),
                    'email_from': company.email or self.env.user.email or False,
                    'auto_delete': True,
                })
            alerts.write({'digest_sent': True})


class FadRule(models.Model):
    _inherit = 'fad.rule'

    @api.model
    def _cron_scan(self):
        super()._cron_scan()
        self.env['fad.alert']._send_digest()
