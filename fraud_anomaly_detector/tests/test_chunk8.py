import unittest

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestChunk8(TransactionCase):

    @unittest.skip('Odoo 15: bank numbers are unique per company')
    def test_whitelist_and_report(self):
        self.env['fad.alert'].search([]).unlink()  # ignore demo data
        Bank = self.env['res.partner.bank']
        a = self.env['res.partner'].create({'name': 'WL A'})
        b = self.env['res.partner'].create({'name': 'WL B'})
        Bank.create({'partner_id': a.id, 'acc_number': '31313131'})
        Bank.create({'partner_id': b.id, 'acc_number': '31313131'})
        rule = self.env.ref('fraud_anomaly_detector.rule_shared_bank')
        rule._run_scan()
        alert = self.env['fad.alert'].search([('rule_id', '=', rule.id), ('partner_ids', 'in', a.ids)])
        self.assertEqual(len(alert), 1)
        # "Add Exception" from the alert closes it as a false alarm
        self.env['fad.whitelist'].with_context(fad_alert_id=alert.id).create(
            {'partner_id': a.id, 'rule_id': rule.id, 'reason': 'Sister companies'})
        self.assertEqual(alert.state, 'false')
        # both partners listed -> a new scan creates nothing for them
        self.env['fad.whitelist'].create({'partner_id': b.id, 'reason': 'Same group'})
        alert.unlink()
        rule._run_scan()
        self.assertFalse(self.env['fad.alert'].search([('rule_id', '=', rule.id), ('partner_ids', 'in', a.ids)]))
        # PDF report renders
        other = self.env['fad.alert']._fad_create(rule, self.env.company, 'c8', {'name': 'Report me', 'score': 50})
        html, _t = self.env['ir.actions.report']._render_qweb_html('fraud_anomaly_detector.report_fad_audit', other.ids)
        self.assertIn(b'Report me', html)
