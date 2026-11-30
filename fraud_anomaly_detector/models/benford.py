import math
from collections import defaultdict

from odoo import _, api, fields, models

EXPECTED = {d: math.log10(1 + 1.0 / d) for d in range(1, 10)}
DIGITS = [(str(d), str(d)) for d in range(1, 10)]


def first_digit(amount):
    s = ('%.2f' % abs(amount)).lstrip('0.')
    return int(s[0]) if s and s[0].isdigit() and s[0] != '0' else 0


class FadBenford(models.Model):
    _name = 'fad.benford'
    _description = "Benford's Law Result"
    _order = 'partner_id, digit'

    company_id = fields.Many2one('res.company', required=True, index=True)
    partner_id = fields.Many2one('res.partner', string='Vendor', help='Empty = all vendors together')
    scope = fields.Char(compute='_compute_scope', store=True)
    digit = fields.Selection(DIGITS, required=True)
    series = fields.Selection([('actual', 'Your bills'), ('expected', "Benford's law")], required=True)
    count = fields.Integer('Bills')
    pct = fields.Float('% of Bills', group_operator='sum')
    mad = fields.Float('Deviation (MAD)', digits=(16, 4), group_operator='max')

    @api.depends('partner_id')
    def _compute_scope(self):
        for r in self:
            r.scope = r.partner_id.display_name or _('All vendors')


class FadDetector(models.AbstractModel):
    _inherit = 'fad.detector'

    def _benford_rows(self, company, partner, amounts):
        digits = [first_digit(a) for a in amounts]
        digits = [d for d in digits if d]
        n = len(digits)
        counts = defaultdict(int)
        for d in digits:
            counts[d] += 1
        mad = sum(abs(counts[d] / n - EXPECTED[d]) for d in range(1, 10)) / 9 if n else 0
        base = {'company_id': company.id, 'partner_id': partner.id if partner else False, 'mad': mad}
        rows = []
        for d in range(1, 10):
            rows.append(dict(base, digit=str(d), series='actual', count=counts[d],
                             pct=round(100.0 * counts[d] / n, 2) if n else 0))
            rows.append(dict(base, digit=str(d), series='expected', pct=round(100 * EXPECTED[d], 2)))
        return rows, mad, n

    def _detect_benford(self, rule, company, Alert):
        bills = self.env['account.move'].sudo().search([
            ('company_id', '=', company.id), ('move_type', '=', 'in_invoice'), ('state', '=', 'posted'),
            ('invoice_date', '>=', self._since(rule)), ('amount_total', '>=', 10)])
        Benford = self.env['fad.benford'].sudo()
        Benford.search([('company_id', '=', company.id)]).unlink()
        by_vendor = defaultdict(list)
        for b in bills:
            by_vendor[b.commercial_partner_id].append(b.amount_total)
        rows, _mad, _n = self._benford_rows(company, None, [b.amount_total for b in bills])
        min_count = rule.min_count or 50
        res = Alert.browse()
        for partner, amounts in by_vendor.items():
            if len(amounts) < min_count:
                continue
            prow, mad, n = self._benford_rows(company, partner, amounts)
            rows += prow
            if mad <= 0.015:  # Nigrini: above 0.015 = nonconformity
                continue
            res |= Alert._fad_create(rule, company, 'benford:%s:%s:%s' % (partner.id, n, round(mad, 3)), {
                'name': _("%(v)s fails Benford's law (deviation %(m)s)", v=partner.display_name, m=round(mad, 3)),
                'details': _('%(n)s bills checked. The first digits of the totals do not follow the natural '
                             'pattern, which can mean invented or adjusted amounts. See Reports > Benford\'s Law.',
                             n=n),
                'score': min(90, int(50 + mad * 1000)),
                'partner_ids': [(6, 0, partner.ids)],
                'res_model': 'res.partner', 'res_id': partner.id,
            })
        Benford.create(rows)
        return res
