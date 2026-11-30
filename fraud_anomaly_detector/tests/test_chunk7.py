from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestChunk7(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.env['account.journal'].search_count([('type', '=', 'purchase')]):
            cls.env['account.chart.template'].try_loading('generic_coa', cls.env.company)
        cls.env['fad.alert'].search([]).unlink()  # ignore demo data
        cls.vendor = cls.env['res.partner'].create({'name': 'C7 Vendor'})
        cls.clerk = cls.env['res.users'].create({
            'name': 'Clerk', 'login': 'fad_clerk', 'email': 'clerk@example.com',
            'group_ids': [(6, 0, [cls.env.ref('account.group_account_manager').id,
                                  cls.env.ref('base.group_user').id])]})
        rule = cls.env.ref('fraud_anomaly_detector.rule_shared_bank')
        cls.alert = cls.env['fad.alert']._fad_create(rule, cls.env.company, 'c7test', {
            'name': 'Test alert', 'score': 90, 'partner_ids': [(6, 0, cls.vendor.ids)]})
        cls.journal = cls.env['account.journal'].search(
            [('type', '=', 'bank'), ('company_id', '=', cls.env.company.id)], limit=1)

    def _payment(self, user):
        return self.env['account.payment'].with_user(user).create({
            'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': self.vendor.id,
            'amount': 100, 'journal_id': self.journal.id})

    def test_hold_payment(self):
        pay = self._payment(self.clerk)
        with self.assertRaises(UserError):
            pay.with_user(self.clerk).action_post()
        # manager may post; a note is logged
        admin = self.env.ref('base.user_admin')
        pay.with_user(admin).action_post()
        self.assertNotEqual(pay.state, 'draft')
        self.assertIn('despite open fraud alerts', pay.message_ids[0].body)
        # false alarm releases the hold
        self.alert.action_false()
        pay2 = self._payment(self.clerk)
        pay2.with_user(self.clerk).action_post()
        self.assertNotEqual(pay2.state, 'draft')

    def test_digest(self):
        self.env.ref('base.user_admin').email = 'admin@example.com'
        before = self.env['mail.mail'].search_count([])
        self.env['fad.alert']._send_digest()
        mail = self.env['mail.mail'].search([], order='id desc', limit=1)
        self.assertEqual(self.env['mail.mail'].search_count([]), before + 1)
        self.assertIn('Test alert', mail.body_html)
        self.assertTrue(self.alert.digest_sent)
        self.env['fad.alert']._send_digest()
        self.assertEqual(self.env['mail.mail'].search_count([]), before + 1, 'no second mail for same alerts')
