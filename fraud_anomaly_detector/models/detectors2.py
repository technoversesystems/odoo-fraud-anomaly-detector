import re
from collections import defaultdict
from datetime import timedelta

from odoo import _, fields, models
from odoo.tools.misc import format_amount


def _digits(phone):
    d = re.sub(r'\D', '', phone or '')
    return d[-9:] if len(d) >= 7 else ''


def _vat(v):
    return re.sub(r'[^0-9A-Z]', '', (v or '').upper())


class FadDetector(models.AbstractModel):
    _inherit = 'fad.detector'

    def _mk(self, Alert, rule, company, fp, name, details, score, partners=None, rec=None,
            amount=0.0, currency=None, severity=None):
        vals = {'name': name, 'details': details, 'score': score,
                'partner_ids': [(6, 0, partners.ids if partners else [])], 'amount': amount}
        if currency:
            vals['currency_id'] = currency.id
        if severity:
            vals['severity'] = severity
        if rec:
            vals.update(res_model=rec._name, res_id=rec.id)
            if rec._name == 'account.move':
                vals['move_ids'] = [(6, 0, rec.ids)]
        return Alert._fad_create(rule, company, fp, vals)

    def _moves(self, company, domain):
        return self.env['account.move'].sudo().search([('company_id', '=', company.id), ('state', '=', 'posted')] + domain)

    # 1. Future-dated entries
    def _detect_future_date(self, rule, company, Alert):
        limit = fields.Date.today() + timedelta(days=rule.days_window or 0)
        res = Alert.browse()
        for m in self._moves(company, [('date', '>', limit)]):
            res |= self._mk(Alert, rule, company, 'future:%s' % m.id,
                            _('%(m)s is dated %(d)s, in the future', m=m.name, d=m.date),
                            _('Posted by %s. Future dates can hide entries from current reports.', m.create_uid.name),
                            60, m.partner_id.commercial_partner_id, m, abs(m.amount_total_signed), m.currency_id)
        return res

    # 2. Backdated entries
    def _detect_backdated(self, rule, company, Alert):
        res = Alert.browse()
        win = rule.days_window or 30
        for m in self._moves(company, [('create_date', '>=', self._since(rule))]):
            gap = (m.create_date.date() - m.date).days
            if gap <= win:
                continue
            res |= self._mk(Alert, rule, company, 'back:%s' % m.id,
                            _('%(m)s backdated %(g)s days', m=m.name, g=gap),
                            _('Created on %(c)s by %(u)s but dated %(d)s.', c=m.create_date.date(), u=m.create_uid.name, d=m.date),
                            min(90, 50 + gap // 10), m.partner_id.commercial_partner_id, m,
                            abs(m.amount_total_signed), m.currency_id)
        return res

    # 3. Vendor details match an internal user
    def _detect_vendor_is_user(self, rule, company, Alert):
        users = self.env['res.users'].sudo().search([('share', '=', False)])
        keys = {}
        for u in users:
            p = u.partner_id
            for k in (('e', (p.email or '').strip().lower()), ('p', _digits(p.phone)), ('v', _vat(p.vat))):
                if k[1]:
                    keys[k] = u
        res = Alert.browse()
        company_partners = self.env['res.company'].sudo().search([]).partner_id
        vendors = self.env['res.partner'].sudo().search([('supplier_rank', '>', 0), ('id', 'not in', (users.partner_id | company_partners).ids)])
        for v in vendors:
            for k in (('e', (v.email or '').strip().lower()), ('p', _digits(v.phone)), ('v', _vat(v.vat))):
                u = k[1] and keys.get(k)
                if u:
                    what = {'e': _('email'), 'p': _('phone'), 'v': _('tax ID')}[k[0]]
                    res |= self._mk(Alert, rule, company, 'vuser:%s:%s' % (v.id, u.id),
                                    _('Vendor %(v)s has the same %(w)s as user %(u)s', v=v.display_name, w=what, u=u.name),
                                    _('A vendor sharing details with an employee may be a fake vendor.'),
                                    85, v, v)
                    break
        return res

    # 4. Outgoing payments without a bill
    def _detect_unmatched_payment(self, rule, company, Alert):
        cutoff = fields.Date.today() - timedelta(days=rule.days_window or 30)
        pays = self.env['account.payment'].sudo().search([
            ('company_id', '=', company.id), ('payment_type', '=', 'outbound'), ('partner_type', '=', 'supplier'),
            ('state', 'not in', ('draft', 'cancel', 'rejected')), ('date', '<=', cutoff), ('date', '>=', self._since(rule))])
        res = Alert.browse()
        for p in pays.filtered(lambda p: not p.reconciled_bill_ids):
            res |= self._mk(Alert, rule, company, 'nobill:%s' % p.id,
                            _('Payment %(p)s has no bill', p=p.display_name),
                            _('%(amt)s paid to %(v)s on %(d)s and still not matched to any vendor bill.',
                              amt=format_amount(self.env, p.amount, p.currency_id), v=p.partner_id.display_name, d=p.date),
                            60, p.partner_id.commercial_partner_id, p, p.amount, p.currency_id)
        return res

    # 5. Vendor paid more than billed (debit balance on payable)
    def _detect_vendor_overpaid(self, rule, company, Alert):
        data = [(self.env['res.partner'].browse(g['partner_id'][0]), g['balance']) for g in self.env['account.move.line'].sudo().read_group(
            [('company_id', '=', company.id), ('parent_state', '=', 'posted'),
             ('account_id.account_type', '=', 'liability_payable'), ('partner_id', '!=', False)],
            ['balance:sum'], ['partner_id'])]
        res = Alert.browse()
        cur = company.currency_id
        for partner, bal in data:
            if cur.compare_amounts(bal, rule.min_amount or 0) <= 0:
                continue
            res |= self._mk(Alert, rule, company, 'overpaid:%s:%s' % (partner.id, int(bal)),
                            _('%(v)s was paid %(amt)s more than billed', v=partner.display_name, amt=format_amount(self.env, bal, cur)),
                            _('The payable account shows a debit balance. Check for a double payment or a missing bill.'),
                            75, partner, partner, bal, cur)
        return res

    # 6. Large bill or payment to a new vendor
    def _detect_new_vendor_big(self, rule, company, Alert):
        res = Alert.browse()
        win = rule.days_window or 30
        for rec, partner, amount, cur, day in self._money_docs(rule, company):
            if amount < (rule.min_amount or 0) or not day or not partner.create_date:
                continue
            age = (day - partner.create_date.date()).days
            if 0 <= age <= win:
                res |= self._mk(Alert, rule, company, 'newv:%s:%s' % (rec._name, rec.id),
                                _('%(amt)s to vendor %(v)s created %(a)s days earlier', amt=format_amount(self.env, amount, cur), v=partner.display_name, a=age),
                                _('New vendors receiving large amounts right away should be verified (address, bank, tax ID).'),
                                70, partner, rec, amount, cur)
        return res

    # 7. Payment right after a bank account change
    def _detect_bank_change_payment(self, rule, company, Alert):
        res = Alert.browse()
        win = timedelta(days=rule.days_window or 7)
        pays = self.env['account.payment'].sudo().search([
            ('company_id', '=', company.id), ('payment_type', '=', 'outbound'),
            ('state', 'not in', ('draft', 'cancel', 'rejected')), ('date', '>=', self._since(rule))])
        for p in pays:
            partner = p.partner_id.commercial_partner_id
            banks = self.env['res.partner.bank'].sudo().with_context(active_test=False).search(
                [('partner_id', 'child_of', partner.id)])
            for b in banks:
                changed = b.write_date if b.write_date and b.write_date > b.create_date else b.create_date
                if partner.create_date and changed - partner.create_date < timedelta(days=1):
                    continue  # bank added together with a brand new vendor
                if changed <= p.create_date <= changed + win:
                    res |= self._mk(Alert, rule, company, 'bankpay:%s:%s' % (p.id, b.id),
                                    _('Payment %(p)s soon after bank change of %(v)s', p=p.display_name, v=partner.display_name),
                                    _('Bank account ****%(a)s was changed on %(c)s by %(u)s; %(amt)s was paid on %(d)s. '
                                      'Call the vendor on a known number to confirm.',
                                      a=(b.acc_number or '')[-4:], c=changed, u=b.write_uid.name,
                                      amt=format_amount(self.env, p.amount, p.currency_id), d=p.date),
                                    85, partner, p, p.amount, p.currency_id, 'high')
                    break
        return res

    # 8. Dormant vendor billing again
    def _detect_dormant_vendor(self, rule, company, Alert):
        res = Alert.browse()
        win = rule.days_window or 365
        bills = self._moves(company, [('move_type', '=', 'in_invoice'), ('invoice_date', '>=', self._since(rule)),
                                      ('amount_total', '>=', rule.min_amount or 0)])
        for b in bills:
            prev = self._moves(company, [('move_type', '=', 'in_invoice'), ('id', '!=', b.id),
                                         ('commercial_partner_id', '=', b.commercial_partner_id.id),
                                         ('invoice_date', '<', b.invoice_date)])
            prev = prev.sorted('invoice_date')[-1:]
            if prev and (b.invoice_date - prev.invoice_date).days >= win:
                res |= self._mk(Alert, rule, company, 'dormant:%s' % b.id,
                                _('%(v)s billed again after %(d)s days', v=b.commercial_partner_id.display_name,
                                  d=(b.invoice_date - prev.invoice_date).days),
                                _('Last bill was %(p)s on %(pd)s.', p=prev.name, pd=prev.invoice_date),
                                55, b.commercial_partner_id, b, b.amount_total, b.currency_id)
        return res

    # 9. Manual entries on cash / bank journals
    def _detect_manual_cash_entry(self, rule, company, Alert):
        Move = self.env['account.move']
        domain = [('move_type', '=', 'entry'), ('journal_id.type', 'in', ('bank', 'cash')),
                  ('date', '>=', self._since(rule))]
        for fname in ('origin_payment_id', 'payment_id', 'statement_line_id'):
            if fname in Move._fields:
                domain.append((fname, '=', False))
        res = Alert.browse()
        for m in self._moves(company, domain):
            amount = sum(m.line_ids.mapped('debit'))
            if amount < (rule.min_amount or 0):
                continue
            res |= self._mk(Alert, rule, company, 'manual:%s' % m.id,
                            _('Manual %(j)s entry %(m)s', j=m.journal_id.name, m=m.name),
                            _('Entered by hand by %s, not from a payment or bank statement.', m.create_uid.name),
                            55, m.line_ids.partner_id.commercial_partner_id, m, amount, m.currency_id)
        return res

    # 10. Duplicate vendors
    def _detect_duplicate_vendor(self, rule, company, Alert):
        vendors = self.env['res.partner'].sudo().search([('supplier_rank', '>', 0), ('parent_id', '=', False)])
        groups = defaultdict(lambda: self.env['res.partner'])
        for v in vendors:
            for k in (('v', _vat(v.vat)), ('e', (v.email or '').strip().lower()), ('p', _digits(v.phone))):
                if k[1]:
                    groups[k] |= v
        res = Alert.browse()
        for (kind, val), parts in groups.items():
            if len(parts) < 2:
                continue
            what = {'e': _('email'), 'p': _('phone'), 'v': _('tax ID')}[kind]
            res |= self._mk(Alert, rule, company, 'dupv:%s:%s' % (kind, '-'.join(map(str, sorted(parts.ids)))),
                            _('%(n)s vendors share the same %(w)s', n=len(parts), w=what),
                            _('Vendors: %s. Merge them or check for double payments.', ', '.join(parts.mapped('display_name'))),
                            45, parts, parts[:1])
        return res
