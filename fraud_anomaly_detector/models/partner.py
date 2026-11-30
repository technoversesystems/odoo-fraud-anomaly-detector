from odoo import api, fields, models

OPEN = ('new', 'review', 'confirmed')


class ResPartner(models.Model):
    _inherit = 'res.partner'

    fad_alert_count = fields.Integer('Fraud Alerts', compute='_compute_fad_risk')
    fad_risk = fields.Integer('Fraud Risk', compute='_compute_fad_risk', search='_search_fad_risk',
                              help='0-100 from open alerts: highest alert score plus 5 per extra alert; '
                                   'confirmed alerts count double')

    @api.model
    def _fad_risk_map(self, partner_ids=None):
        domain = [('state', 'in', OPEN), ('main_partner_id', '!=', False)]
        if partner_ids is not None:
            domain.append(('main_partner_id', 'in', partner_ids))
        res = {}
        for a in self.env['fad.alert'].sudo().search(domain):
            pid = a.main_partner_id.id
            top, n = res.get(pid, (0, 0))
            res[pid] = (max(top, a.score * (2 if a.state == 'confirmed' else 1)), n + 1)
        return {pid: min(100, top + 5 * (n - 1)) for pid, (top, n) in res.items()}

    def _compute_fad_risk(self):
        ids = [i for i in self.ids if isinstance(i, int)]
        risk = self._fad_risk_map(ids)
        counts = {g['main_partner_id'][0]: g['main_partner_id_count'] for g in self.env['fad.alert'].sudo().read_group(
            [('main_partner_id', 'in', ids)], ['main_partner_id'], ['main_partner_id'])}
        for p in self:
            p.fad_risk = risk.get(p.id, 0)
            p.fad_alert_count = counts.get(p.id, 0) if p.id else 0

    def _search_fad_risk(self, operator, value):
        risk = self._fad_risk_map()
        ops = {'>': lambda a: a > value, '>=': lambda a: a >= value, '<': lambda a: a < value,
               '<=': lambda a: a <= value, '=': lambda a: a == value}
        if operator not in ops:
            return [('id', '=', 0)]
        return [('id', 'in', [pid for pid, r in risk.items() if ops[operator](r)])]

    def action_fad_alerts(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('fraud_anomaly_detector.action_fad_alert')
        action.update(domain=[('main_partner_id', '=', self.id)], context={})
        return action
