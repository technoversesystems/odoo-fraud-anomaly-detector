import logging

from odoo import api, fields, models

from .alert import SEVERITY

_logger = logging.getLogger(__name__)


class FadRule(models.Model):
    _name = 'fad.rule'
    _description = 'Fraud Detection Rule'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True, readonly=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    description = fields.Text(translate=True)
    severity = fields.Selection(SEVERITY, default='medium', required=True)
    days_window = fields.Integer('Days Window', default=7,
                                 help='Duplicate bills: max days between invoice dates')
    lookback_days = fields.Integer('Look Back (days)', default=365,
                                   help='Only entries from this many days back are scanned')
    hour_from = fields.Integer('Office Hours From', default=8)
    hour_to = fields.Integer('Office Hours To', default=20)
    check_weekend = fields.Boolean('Flag Weekends', default=True)
    min_amount = fields.Float('Minimum Amount', default=1000)
    round_to = fields.Float('Round To', default=1000, help='Round amounts: multiple of this value')
    limit_amount = fields.Float('Approval Limit', default=10000)
    band_pct = fields.Float('Band Below Limit (%)', default=5)
    max_discount = fields.Float('Max Discount (%)', default=20)
    min_count = fields.Integer('Minimum Sample', default=50, help="Benford's law: minimum number of bills per vendor")
    alert_count = fields.Integer(compute='_compute_alert_count')
    last_run = fields.Datetime(readonly=True)

    _sql_constraints = [('code_uniq', 'unique(code)', 'Rule code must be unique.')]

    def _compute_alert_count(self):
        counts = {g['rule_id'][0]: g['rule_id_count'] for g in self.env['fad.alert'].read_group(
            [('rule_id', 'in', self.ids)], ['rule_id'], ['rule_id'])}
        for rule in self:
            rule.alert_count = counts.get(rule.id, 0)

    def action_view_alerts(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('fraud_anomaly_detector.action_fad_alert')
        action['domain'] = [('rule_id', '=', self.id)]
        return action

    def action_run(self):
        return self._run_scan()

    def _run_scan(self, companies=None):
        """Run each active rule for each company. Returns number of new alerts."""
        companies = companies or self.env['res.company'].search([])
        Alert = self.env['fad.alert'].sudo()
        total = 0
        for rule in self.filtered('active'):
            method = getattr(self.env['fad.detector'], '_detect_%s' % rule.code, None)
            if not method:
                continue
            for company in companies:
                try:
                    with self.env.cr.savepoint():
                        total += len(method(rule, company, Alert))
                except Exception:
                    _logger.exception('Fraud rule %s failed for company %s', rule.code, company.id)
            rule.sudo().last_run = fields.Datetime.now()
        return total

    @api.model
    def _cron_scan(self):
        self.search([])._run_scan()
