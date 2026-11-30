import re

import pytz
from collections import defaultdict
from datetime import timedelta

from odoo import _, fields, models
from odoo.tools.misc import format_amount


def _norm(text):
    return re.sub(r'[^0-9a-z]', '', (text or '').lower())


class FadDetector(models.AbstractModel):
    _name = 'fad.detector'
    _description = 'Fraud Detectors'

    def _since(self, rule):
        return fields.Date.today() - timedelta(days=rule.lookback_days or 365)

    # ------------------------------------------------------------------
    # 1. Duplicate vendor bills
    # ------------------------------------------------------------------
    def _detect_duplicate_bill(self, rule, company, Alert):
        moves = self.env['account.move'].sudo().search([
            ('company_id', '=', company.id),
            ('move_type', 'in', ('in_invoice', 'in_refund')),
            ('state', '=', 'posted'),
            ('invoice_date', '>=', self._since(rule)),
        ], order='invoice_date, id')
        groups = defaultdict(list)
        for m in moves:
            key = (m.move_type, m.commercial_partner_id.id, m.currency_id.id,
                   round(m.amount_total, m.currency_id.decimal_places))
            groups[key].append(m)
        created = Alert.browse()
        window = rule.days_window or 0
        for bills in groups.values():
            for i, a in enumerate(bills):
                for b in bills[i + 1:]:
                    same_ref = _norm(a.ref) and _norm(a.ref) == _norm(b.ref)
                    close = a.invoice_date and b.invoice_date and \
                        abs((b.invoice_date - a.invoice_date).days) <= window
                    if not (same_ref or close):
                        continue
                    why = _('same vendor reference %s', a.ref) if same_ref else \
                        _('dated %s days apart', abs((b.invoice_date - a.invoice_date).days))
                    created |= Alert._fad_create(rule, company, 'dup:%s-%s' % (a.id, b.id), {
                        'name': _('Possible duplicate bill: %(a)s / %(b)s', a=a.name, b=b.name),
                        'details': _('%(p)s billed %(amt)s twice, %(why)s.',
                                     p=a.commercial_partner_id.display_name,
                                     amt=format_amount(self.env, a.amount_total, a.currency_id), why=why),
                        'score': 90 if same_ref else 70,
                        'severity': 'high' if same_ref else rule.severity,
                        'move_ids': [(6, 0, [a.id, b.id])],
                        'partner_ids': [(6, 0, a.commercial_partner_id.ids)],
                        'amount': b.amount_total,
                        'currency_id': b.currency_id.id,
                        'res_model': 'account.move', 'res_id': b.id,
                    })
        return created

    # ------------------------------------------------------------------
    # 2. One bank account used by different partners
    # ------------------------------------------------------------------
    def _detect_shared_bank(self, rule, company, Alert):
        banks = self.env['res.partner.bank'].sudo().with_context(active_test=False).search([
            '|', ('company_id', '=', False), ('company_id', '=', company.id),
        ])
        by_acc = defaultdict(lambda: self.env['res.partner'])
        for bank in banks:
            acc = _norm(bank.acc_number)
            if len(acc) >= 4:
                by_acc[acc] |= bank.partner_id.commercial_partner_id
        created = Alert.browse()
        for acc, partners in by_acc.items():
            if len(partners) < 2:
                continue
            masked = '****' + acc[-4:]
            created |= Alert._fad_create(
                rule, company, 'bank:%s:%s' % (acc, '-'.join(map(str, sorted(partners.ids)))), {
                    'name': _('Bank account %(acc)s shared by %(n)s partners', acc=masked, n=len(partners)),
                    'details': _('The same bank account is saved on: %s. A fake vendor often uses '
                                 'an employee\'s or another vendor\'s account.',
                                 ', '.join(partners.mapped('display_name'))),
                    'score': 80,
                    'partner_ids': [(6, 0, partners.ids)],
                    'res_model': 'res.partner', 'res_id': partners[:1].id,
                })
        return created

    # ------------------------------------------------------------------
    # 3/4. Payments and bank details created or edited after hours
    # ------------------------------------------------------------------
    def _off_hours(self, rule, dt, user):
        """Return a reason string when dt (UTC) is outside office hours for user, else ''."""
        if not dt:
            return ''
        tz = pytz.timezone(user.tz or self.env.company.partner_id.tz or 'UTC')
        local = pytz.utc.localize(dt).astimezone(tz)
        if rule.check_weekend and local.weekday() >= 5:
            return _('on a %s', local.strftime('%A'))
        if not (rule.hour_from <= local.hour < rule.hour_to):
            return _('at %s', local.strftime('%H:%M'))
        return ''

    def _off_hours_scan(self, rule, company, Alert, records, label, partner_of, amount_of):
        created = Alert.browse()
        for rec in records:
            for kind, dt, user in (('create', rec.create_date, rec.create_uid),
                                   ('write', rec.write_date, rec.write_uid)):
                if kind == 'write' and rec.write_date == rec.create_date:
                    continue
                why = self._off_hours(rule, dt, user)
                if not why or user._is_superuser():
                    continue
                partner = partner_of(rec)
                created |= Alert._fad_create(rule, company, 'oh:%s:%s:%s:%s' % (rec._name, rec.id, kind, dt), {
                    'name': _('%(label)s %(what)s %(why)s by %(user)s', label=label,
                              what=_('created') if kind == 'create' else _('changed'),
                              why=why, user=user.name),
                    'details': _('%(rec)s was %(what)s %(why)s (user time zone). Check that the change was expected.',
                                 rec=rec.display_name, what=_('created') if kind == 'create' else _('changed'), why=why),
                    'score': 60 if kind == 'create' else 70,
                    'partner_ids': [(6, 0, partner.ids)],
                    'amount': amount_of(rec),
                    'res_model': rec._name, 'res_id': rec.id,
                })
        return created

    def _detect_off_hours_payment(self, rule, company, Alert):
        pays = self.env['account.payment'].sudo().search([
            ('company_id', '=', company.id), ('state', '!=', 'cancel'),
            ('create_date', '>=', self._since(rule)),
        ])
        return self._off_hours_scan(rule, company, Alert, pays, _('Payment'),
                                    lambda p: p.partner_id.commercial_partner_id, lambda p: p.amount)

    def _detect_off_hours_bank(self, rule, company, Alert):
        banks = self.env['res.partner.bank'].sudo().with_context(active_test=False).search([
            '|', ('company_id', '=', False), ('company_id', '=', company.id),
            ('write_date', '>=', self._since(rule)),
        ])
        return self._off_hours_scan(rule, company, Alert, banks, _('Bank account'),
                                    lambda b: b.partner_id.commercial_partner_id, lambda b: 0.0)

    # ------------------------------------------------------------------
    # 5/6. Round amounts and amounts just below the approval limit
    # ------------------------------------------------------------------
    def _money_docs(self, rule, company):
        """(record, partner, amount, currency, date) for posted vendor bills and outgoing payments."""
        since = self._since(rule)
        bills = self.env['account.move'].sudo().search([
            ('company_id', '=', company.id), ('move_type', '=', 'in_invoice'),
            ('state', '=', 'posted'), ('invoice_date', '>=', since)])
        pays = self.env['account.payment'].sudo().search([
            ('company_id', '=', company.id), ('payment_type', '=', 'outbound'),
            ('state', 'not in', ('draft', 'cancel')), ('date', '>=', since)])
        docs = [(b, b.commercial_partner_id, b.amount_total, b.currency_id, b.invoice_date) for b in bills]
        docs += [(p, p.partner_id.commercial_partner_id, p.amount, p.currency_id, p.date) for p in pays]
        return docs

    def _detect_round_amount(self, rule, company, Alert):
        created = Alert.browse()
        step = rule.round_to or 1000
        for rec, partner, amount, cur, _d in self._money_docs(rule, company):
            if amount < (rule.min_amount or 0) or cur.compare_amounts(amount % step, 0) != 0 \
                    and cur.compare_amounts(amount % step, step) != 0:
                continue
            created |= Alert._fad_create(rule, company, 'round:%s:%s' % (rec._name, rec.id), {
                'name': _('Round amount %(amt)s on %(doc)s', amt=format_amount(self.env, amount, cur), doc=rec.display_name),
                'details': _('%(p)s: total is an exact multiple of %(step)s. Ask for the supporting invoice or quote.',
                             p=partner.display_name, step=step),
                'score': 40 if amount < step * 10 else 55,
                'partner_ids': [(6, 0, partner.ids)],
                'move_ids': [(6, 0, rec.ids)] if rec._name == 'account.move' else [],
                'amount': amount, 'currency_id': cur.id,
                'res_model': rec._name, 'res_id': rec.id,
            })
        return created

    def _detect_below_limit(self, rule, company, Alert):
        created = Alert.browse()
        limit = rule.limit_amount
        if not limit:
            return created
        low = limit * (1 - (rule.band_pct or 5) / 100.0)
        hits = [d for d in self._money_docs(rule, company) if low <= d[2] < limit]
        for rec, partner, amount, cur, day in hits:
            near = [d for d in hits if d[1] == partner and d[4] and day and abs((d[4] - day).days) <= 30]
            many = len(near) >= 2
            created |= Alert._fad_create(rule, company, 'limit:%s:%s' % (rec._name, rec.id), {
                'name': _('%(amt)s just below the %(lim)s limit on %(doc)s',
                          amt=format_amount(self.env, amount, cur), lim=format_amount(self.env, limit, cur), doc=rec.display_name),
                'details': _('%(p)s has %(n)s document(s) between %(low)s and %(lim)s within 30 days. '
                             'Splitting a purchase to stay under the approval limit is a known pattern.',
                             p=partner.display_name, n=len(near), low=format_amount(self.env, low, cur), lim=format_amount(self.env, limit, cur)),
                'score': 80 if many else 50,
                'severity': 'high' if many else rule.severity,
                'partner_ids': [(6, 0, partner.ids)],
                'move_ids': [(6, 0, rec.ids)] if rec._name == 'account.move' else [],
                'amount': amount, 'currency_id': cur.id,
                'res_model': rec._name, 'res_id': rec.id,
            })
        return created

    # ------------------------------------------------------------------
    # 7. Discount above the limit on customer invoices
    # ------------------------------------------------------------------
    def _detect_high_discount(self, rule, company, Alert):
        created = Alert.browse()
        cap = rule.max_discount or 0
        lines = self.env['account.move.line'].sudo().search([
            ('company_id', '=', company.id), ('move_id.move_type', '=', 'out_invoice'),
            ('parent_state', '=', 'posted'), ('display_type', '=', False), ('exclude_from_invoice_tab', '=', False),
            ('discount', '>', cap), ('move_id.invoice_date', '>=', self._since(rule))])
        by_move = defaultdict(lambda: self.env['account.move.line'])
        for line in lines:
            by_move[line.move_id] |= line
        for move, mlines in by_move.items():
            top = max(mlines.mapped('discount'))
            lost = sum(l.price_unit * l.quantity * l.discount / 100.0 for l in mlines)
            seller = move.invoice_user_id or move.create_uid
            created |= Alert._fad_create(rule, company, 'disc:%s' % move.id, {
                'name': _('%(d)s%% discount on %(doc)s (limit %(cap)s%%)', d=round(top, 2), doc=move.name, cap=cap),
                'details': _('%(n)s line(s) above the limit for %(p)s, given by %(u)s. Discount value: %(lost)s.',
                             n=len(mlines), p=move.commercial_partner_id.display_name, u=seller.name,
                             lost=format_amount(self.env, lost, move.currency_id)),
                'score': min(95, 50 + int(top - cap)),
                'severity': 'high' if top >= cap * 2 else rule.severity,
                'partner_ids': [(6, 0, move.commercial_partner_id.ids)],
                'move_ids': [(6, 0, move.ids)],
                'amount': lost, 'currency_id': move.currency_id.id,
                'res_model': 'account.move', 'res_id': move.id,
            })
        return created
