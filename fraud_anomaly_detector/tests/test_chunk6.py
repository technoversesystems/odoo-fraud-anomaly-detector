from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestChunk6(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.env['account.journal'].search_count([('type', '=', 'purchase')]):
            cls.env['account.chart.template'].try_loading('generic_coa', cls.env.company)
        cls.env['fad.alert'].search([]).unlink()  # ignore demo data
        cls.vendor = cls.env['res.partner'].create({'name': 'C6 Vendor'})
        cls.Alert = cls.env['fad.alert']
        cls.bank_journal = cls.env['account.journal'].search(
            [('type', '=', 'bank'), ('company_id', '=', cls.env.company.id)], limit=1)

    def _run(self, code):
        rule = self.env.ref('fraud_anomaly_detector.rule_' + code)
        rule.lookback_days = 100000
        rule._run_scan()
        return self.Alert.search([('rule_id', '=', rule.id)])

    def _pay(self, amount, days_ago=0):
        p = self.env['account.payment'].create({
            'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': self.vendor.id,
            'amount': amount, 'date': fields.Date.today() - timedelta(days=days_ago),
            'journal_id': self.bank_journal.id})
        p.action_post()
        return p

    def test_payments(self):
        p = self._pay(3000, days_ago=40)
        self.assertIn(p.id, self._run('unmatched_payment').mapped('res_id'))
        over = self._run('vendor_overpaid')
        self.assertEqual(over.main_partner_id, self.vendor)
        # risk score and partner button
        self.assertGreater(self.vendor.fad_risk, 0)
        self.assertEqual(self.vendor.fad_alert_count, 2)
        self.assertIn(self.vendor, self.env['res.partner'].search([('fad_risk', '>', 0)]))
        self.assertFalse(over.user_id)  # partner alerts have no "done by"
        nobill = self._run('unmatched_payment')
        self.assertEqual(nobill.user_id, p.create_uid)

    def test_bank_change_payment(self):
        bank = self.env['res.partner.bank'].create({'partner_id': self.vendor.id, 'account_number': '12121212'})
        p = self._pay(700)
        self.env.flush_all()
        self.env.cr.execute("UPDATE res_partner SET create_date = now() - interval '20 days' WHERE id=%s", (self.vendor.id,))
        self.env.cr.execute("UPDATE res_partner_bank SET create_date = now() - interval '2 days', "
                            "write_date = now() - interval '2 days' WHERE id=%s", (bank.id,))
        self.env.invalidate_all()
        self.assertIn(p.id, self._run('bank_change_payment').mapped('res_id'))

    def test_manual_cash_and_future(self):
        acc = self.env['account.account'].search([('company_ids', 'in', self.env.company.id),
                                                  ('account_type', '=', 'expense')], limit=1)
        move = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.bank_journal.id, 'date': fields.Date.today(),
            'line_ids': [(0, 0, {'account_id': acc.id, 'debit': 2500, 'credit': 0}),
                         (0, 0, {'account_id': self.bank_journal.default_account_id.id, 'debit': 0, 'credit': 2500})]})
        move.action_post()
        self.assertIn(move, self._run('manual_cash_entry').move_ids)
        fut = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.bank_journal.id,
            'date': fields.Date.today() + timedelta(days=60),
            'line_ids': [(0, 0, {'account_id': acc.id, 'debit': 10, 'credit': 0}),
                         (0, 0, {'account_id': self.bank_journal.default_account_id.id, 'debit': 0, 'credit': 10})]})
        fut.action_post()
        self.assertIn(fut, self._run('future_date').move_ids)
