from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDetectors(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.env['account.journal'].search_count([('type', '=', 'purchase')]):
            cls.env['account.chart.template'].try_loading('generic_coa', cls.env.company)
        cls.env['fad.alert'].search([]).unlink()  # ignore demo data
        cls.vendor = cls.env['res.partner'].create({'name': 'FAD Vendor'})
        cls.vendor2 = cls.env['res.partner'].create({'name': 'FAD Other'})
        cls.Alert = cls.env['fad.alert']
        cls.rule_dup = cls.env.ref('fraud_anomaly_detector.rule_duplicate_bill')
        cls.rule_bank = cls.env.ref('fraud_anomaly_detector.rule_shared_bank')

    def _bill(self, partner, amount, ref, date):
        move = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': partner.id, 'ref': ref,
            'invoice_date': date,
            'invoice_line_ids': [(0, 0, {'name': 'Service', 'quantity': 1, 'price_unit': amount, 'tax_ids': [(6, 0, [])]})],
        })
        move.action_post()
        return move

    def test_duplicate_bill_same_ref(self):
        today = fields.Date.today()
        a = self._bill(self.vendor, 1500, 'INV-77', today.replace(day=1))
        b = self._bill(self.vendor, 1500, 'inv 77', today)
        self._bill(self.vendor2, 1500, 'X1', today)  # other vendor: no pair
        self.rule_dup._run_scan()
        alerts = self.Alert.search([('rule_id', '=', self.rule_dup.id)])
        self.assertEqual(len(alerts), 1)
        self.assertEqual(set(alerts.move_ids.ids), {a.id, b.id})
        self.assertEqual(alerts.severity, 'high')
        # second scan must not duplicate the alert
        self.rule_dup._run_scan()
        self.assertEqual(self.Alert.search_count([('rule_id', '=', self.rule_dup.id)]), 1)

    def test_duplicate_bill_window(self):
        d = fields.Date.from_string('2026-01-10')
        self.rule_dup.lookback_days = 100000
        self._bill(self.vendor, 900, 'A', d)
        self._bill(self.vendor, 900, 'B', fields.Date.from_string('2026-01-14'))
        self._bill(self.vendor, 900, 'C', fields.Date.from_string('2026-03-01'))
        self.rule_dup._run_scan()
        alerts = self.Alert.search([('rule_id', '=', self.rule_dup.id)])
        self.assertEqual(len(alerts), 1, 'only the two bills 4 days apart are a pair')

    def test_shared_bank(self):
        Bank = self.env['res.partner.bank']
        Bank.create({'partner_id': self.vendor.id, 'account_number': 'PK36 SCBL 0000 0011 2345 6702'})
        Bank.create({'partner_id': self.vendor2.id, 'account_number': 'pk36scbl0000001123456702'})
        self.rule_bank._run_scan()
        alert = self.Alert.search([('rule_id', '=', self.rule_bank.id)])
        self.assertEqual(len(alert), 1)
        self.assertEqual(set(alert.partner_ids.ids), {self.vendor.id, self.vendor2.id})
        self.assertIn('6702', alert.name)

    def test_review_flow(self):
        self.env['res.partner.bank'].create({'partner_id': self.vendor.id, 'account_number': '11112222'})
        self.env['res.partner.bank'].create({'partner_id': self.vendor2.id, 'account_number': '11112222'})
        self.rule_bank._run_scan()
        alert = self.Alert.search([('rule_id', '=', self.rule_bank.id)])
        alert.action_review()
        self.assertEqual(alert.state, 'review')
        alert.action_false()
        self.assertEqual(alert.state, 'false')
        self.assertEqual(self.rule_bank.alert_count, 1)

    def test_off_hours_bank(self):
        rule = self.env.ref('fraud_anomaly_detector.rule_off_hours_bank')
        user = self.env['res.users'].create({'name': 'Night Clerk', 'login': 'fad_night', 'tz': 'UTC'})
        bank = self.env['res.partner.bank'].create({'partner_id': self.vendor.id, 'account_number': '99887766'})
        ok = self.env['res.partner.bank'].create({'partner_id': self.vendor2.id, 'account_number': '55554444'})
        self.env.flush_all()
        # Wednesday 23:30 = after hours; Wednesday 10:00 = office hours
        self.env.cr.execute("UPDATE res_partner_bank SET create_uid=%s, write_uid=%s, create_date=%s, write_date=%s WHERE id=%s",
                            (user.id, user.id, '2026-11-11 23:30:00', '2026-11-11 23:30:00', bank.id))
        self.env.cr.execute("UPDATE res_partner_bank SET create_uid=%s, write_uid=%s, create_date=%s, write_date=%s WHERE id=%s",
                            (user.id, user.id, '2026-11-11 10:00:00', '2026-11-11 10:00:00', ok.id))
        self.env.invalidate_all()
        rule.lookback_days = 100000
        rule._run_scan()
        alerts = self.Alert.search([('rule_id', '=', rule.id)])
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts.res_id, bank.id)
        self.assertIn('23:30', alerts.name)
        self.env.flush_all()
        # weekend (Saturday 11:00) is flagged too
        self.env.cr.execute("UPDATE res_partner_bank SET write_uid=%s, write_date=%s WHERE id=%s", (user.id, '2026-11-14 11:00:00', ok.id))
        self.env.invalidate_all()
        rule._run_scan()
        self.assertEqual(self.Alert.search_count([('rule_id', '=', rule.id)]), 2)

    def test_round_and_below_limit(self):
        today = fields.Date.today()
        rnd = self.env.ref('fraud_anomaly_detector.rule_round_amount')
        lim = self.env.ref('fraud_anomaly_detector.rule_below_limit')
        r = self._bill(self.vendor, 5000, 'R1', today)
        self._bill(self.vendor, 4321.5, 'R2', today)          # not round
        self._bill(self.vendor2, 9700, 'L1', today)           # below 10k limit, round? no (9700 % 1000)
        self._bill(self.vendor2, 9800, 'L2', today)           # second one -> split pattern
        rnd._run_scan()
        alerts = self.Alert.search([('rule_id', '=', rnd.id)])
        self.assertEqual(alerts.res_id, r.id)
        lim._run_scan()
        alerts = self.Alert.search([('rule_id', '=', lim.id)])
        self.assertEqual(len(alerts), 2)
        self.assertTrue(all(a.severity == 'high' for a in alerts))

    def test_high_discount(self):
        rule = self.env.ref('fraud_anomaly_detector.rule_high_discount')
        def inv(disc):
            m = self.env['account.move'].create({
                'move_type': 'out_invoice', 'partner_id': self.vendor.id, 'invoice_date': fields.Date.today(),
                'invoice_line_ids': [(0, 0, {'name': 'X', 'quantity': 2, 'price_unit': 100,
                                             'discount': disc, 'tax_ids': [(6, 0, [])]})]})
            m.action_post()
            return m
        bad, _ok = inv(45), inv(10)
        rule._run_scan()
        alert = self.Alert.search([('rule_id', '=', rule.id)])
        self.assertEqual(alert.res_id, bad.id)
        self.assertEqual(alert.severity, 'high')
        self.assertAlmostEqual(alert.amount, 90)

    def _run(self, xmlid):
        rule = self.env.ref('fraud_anomaly_detector.rule_' + xmlid)
        rule.lookback_days = 100000
        rule._run_scan()
        return self.Alert.search([('rule_id', '=', rule.id)])

    def test_more_detectors(self):
        today = fields.Date.today()
        # Benford: 30 bills all starting with 9 -> fails
        bf = self.env.ref('fraud_anomaly_detector.rule_benford')
        bf.min_count = 20
        for i in range(25):
            self._bill(self.vendor, 900 + i * 3, 'B%s' % i, today)
        self.assertEqual(len(self._run('benford')), 1)
        self.assertEqual(self.env['fad.benford'].search_count([('partner_id', '=', self.vendor.id)]), 18)
        # vendor sharing the admin's email
        self.env.ref('base.user_admin').partner_id.email = 'boss@example.com'
        fake = self.env['res.partner'].create({'name': 'Fake Co', 'email': 'Boss@Example.com', 'supplier_rank': 1})
        self.assertEqual(self._run('vendor_is_user').partner_ids, fake)
        # duplicate vendors by VAT
        self.env['res.partner'].create({'name': 'Dup A', 'vat': 'X-123456', 'supplier_rank': 1})
        self.env['res.partner'].create({'name': 'Dup B', 'vat': 'x123456', 'supplier_rank': 1})
        self.assertEqual(len(self._run('duplicate_vendor')), 1)
        # new vendor with a big bill
        newv = self.env['res.partner'].create({'name': 'Brand New'})
        self._bill(newv, 8000, 'N1', today)
        self.assertIn(newv, self._run('new_vendor_big').partner_ids)
        # backdated bill: dated 90 days before creation
        old = self._bill(self.vendor2, 120, 'OLD', today - timedelta(days=90))
        self.assertIn(old, self._run('backdated').move_ids)
        # dormant vendor: bills 400 days apart
        self._bill(self.vendor2, 50, 'D0', today - timedelta(days=500))
        late = self._bill(self.vendor2, 2500, 'D1', today - timedelta(days=95))
        self.assertIn(late, self._run('dormant_vendor').move_ids)
