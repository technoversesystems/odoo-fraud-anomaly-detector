from datetime import timedelta

from odoo import api, fields, models


class FadAlert(models.Model):
    _inherit = 'fad.alert'

    @api.model
    def _fad_demo(self):
        """Realistic demo data: vendors, bills, payments and bank accounts that trigger the rules."""
        env = self.env
        if env['res.partner'].search_count([('name', '=', 'Apex Office Supplies')]):
            return
        today = fields.Date.today()
        P = env['res.partner']
        mk = lambda n, **kw: P.create(dict(name=n, is_company=True, supplier_rank=1, **kw))
        apex = mk('Apex Office Supplies', email='orders@apexoffice.example', vat='PK1234567')
        swift = mk('Swift Logistics', phone='+92 300 1112233')
        nova = mk('Nova IT Services')
        ghost = mk('Prime Consulting Group', email='sara.k@ourcompany.example')
        apex2 = mk('Apex Office Supply Co', vat='pk-1234567')
        green = mk('Green Facility Mgmt')
        customer = P.create({'name': 'Lakeside Retail', 'is_company': True, 'customer_rank': 1})
        sara = env['res.users'].create({'name': 'Sara Khan', 'login': 'sara.demo', 'email': 'sara.k@ourcompany.example',
                                        'tz': 'Asia/Karachi', 'groups_id': [(4, env.ref('account.group_account_manager').id)]})
        Bank = env['res.partner.bank']
        Bank.create({'partner_id': nova.id, 'acc_number': 'PK36SCBL0000001123456702'})
        Bank.create({'partner_id': ghost.id, 'acc_number': 'PK36 SCBL 0000 0011 2345 6702'})
        swift_bank = Bank.create({'partner_id': swift.id, 'acc_number': 'PK11HABB0000777788889999'})

        def bill(p, amount, ref, day, user=sara):
            m = env['account.move'].with_user(user).create({
                'move_type': 'in_invoice', 'partner_id': p.id, 'ref': ref, 'invoice_date': day,
                'invoice_line_ids': [(0, 0, {'name': 'Services', 'quantity': 1, 'price_unit': amount,
                                             'tax_ids': [(6, 0, [])]})]})
            m.action_post()
            return m

        bill(apex, 1840.50, 'AP-2291', today - timedelta(days=12))
        bill(apex, 1840.50, 'ap 2291', today - timedelta(days=3))             # duplicate
        bill(green, 5000, 'GF-11', today - timedelta(days=20))                # round
        bill(green, 12000, 'GF-12', today - timedelta(days=5))                # round
        bill(swift, 9750, 'SW-801', today - timedelta(days=18))               # below limit
        bill(swift, 9890, 'SW-802', today - timedelta(days=9))                # split pattern
        bill(nova, 7600, 'NV-1', today - timedelta(days=2))                   # new vendor, big
        bill(apex2, 640, 'AS-7', today - timedelta(days=40))
        bill(green, 210, 'GF-OLD', today - timedelta(days=500))
        bill(green, 3150, 'GF-13', today - timedelta(days=60), user=env.user)  # dormant gap
        for i in range(30):                                                    # Benford outlier
            bill(ghost, 7000 + (i * 397) % 2900, 'PCG-%03d' % i, today - timedelta(days=i * 3))
        inv = env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': customer.id, 'invoice_date': today - timedelta(days=4),
            'invoice_user_id': sara.id,
            'invoice_line_ids': [(0, 0, {'name': 'Display units', 'quantity': 10, 'price_unit': 450,
                                         'discount': 45, 'tax_ids': [(6, 0, [])]})]})
        inv.action_post()
        journal = env['account.journal'].search([('type', '=', 'bank'), ('company_id', '=', env.company.id)], limit=1)
        pay = env['account.payment'].with_user(sara).create({
            'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': swift.id,
            'amount': 9890, 'date': today - timedelta(days=1), 'journal_id': journal.id})
        pay.action_post()
        env['base'].flush()
        # after-hours bank change on Swift, then the payment two days later
        cr = env.cr
        cr.execute("UPDATE res_partner SET create_date = now() - interval '200 days' WHERE id IN %s",
                   (tuple((apex | swift | green | ghost | apex2).ids),))
        cr.execute("UPDATE res_partner_bank SET create_date = now() - interval '30 days', write_uid=%s, write_date = date_trunc('day', now()) - interval '3 days' "
                   "+ interval '18 hours 40 minutes' WHERE id=%s", (sara.id, swift_bank.id))
        cr.execute("UPDATE account_payment SET create_date = now() - interval '1 day' WHERE id=%s", (pay.id,))
        cr.execute("UPDATE account_move SET create_date = invoice_date + time '10:15' "
                   "WHERE move_type IN ('in_invoice', 'out_invoice') AND ref IS DISTINCT FROM 'GF-13'")
        env['base'].invalidate_cache()
        env.ref('fraud_anomaly_detector.rule_benford').min_count = 25
        env['fad.rule'].search([])._run_scan()
        alerts = self.search([], order='id')
        if len(alerts) > 3:
            alerts[0].write({'state': 'review', 'reviewer_id': env.user.id})
            alerts[1].write({'state': 'confirmed', 'reviewer_id': env.user.id,
                             'note': 'Vendor confirmed the second bill was sent by mistake. Credit note requested.'})
            alerts[2].write({'state': 'false', 'reviewer_id': env.user.id, 'note': 'Fixed monthly fee.'})
        return True
