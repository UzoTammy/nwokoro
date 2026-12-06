"""Net worth forecast: the latest record grown at a rate per asset class.

Investments, stocks, business and fixed assets compound at their annual rates; savings and
liabilities are held flat. The page, the PDF and the email all use `forecast()`, so they
always agree.
"""
import calendar
import datetime
from dataclasses import dataclass, asdict
from decimal import Decimal
from urllib.parse import urlencode

from django.utils import timezone

from account.models import Preference
from .models import FinancialData, Investment
from .tools import usd_rates, to_usd

PARTS = ('savings', 'investment', 'stock', 'business', 'fixed_asset', 'liability')
MAX_MONTHS = 360
RATE_LIMITS = (-100, 500)


def add_months(day, months):
    raw = day.month + months
    year, month = day.year + (raw - 1) // 12, (raw - 1) % 12 + 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def investment_rate(user, rates):
    """What open investments earn a year, weighted by their USD principal. With none open,
    the plain average of past ones; with none at all, 0."""
    investments = list(Investment.objects.filter(owner=user))
    active = [(inv, to_usd(inv.principal, rates)) for inv in investments if inv.is_active]
    weighted = [(inv.rate, usd.amount) for inv, usd in active if usd is not None and usd.amount > 0]
    if weighted:
        total = sum(w for _, w in weighted)
        return round(float(sum(Decimal(str(r)) * w for r, w in weighted) / total), 2)
    past = [inv.rate for inv in investments if not inv.is_active]
    return round(sum(past) / len(past), 2) if past else 0.0


@dataclass
class Assumptions:
    months: int
    rate_inv: float
    rate_stock: float
    rate_biz: float
    rate_fa: float

    LABELS = {'rate_inv': 'Investments', 'rate_stock': 'Stocks', 'rate_biz': 'Business',
              'rate_fa': 'Fixed assets'}

    @classmethod
    def defaults(cls, user, rates):
        pref, _ = Preference.objects.get_or_create(user=user)
        return cls(months=pref.forecast_period_months, rate_inv=investment_rate(user, rates),
                   rate_stock=float(pref.forecast_rate_stock), rate_biz=float(pref.forecast_rate_business),
                   rate_fa=float(pref.forecast_rate_fixed_asset))

    @classmethod
    def from_params(cls, params, defaults):
        """The assumptions in `params` (`months`, or `period` with `unit` months/years, and the
        rates), each falling back to `defaults` when missing; plus messages for bad values."""
        values, errors = asdict(defaults), []
        period = params.get('period', params.get('months', ''))
        if period != '':
            try:
                months = int(period) * (12 if params.get('unit') == 'years' else 1)
                if not 1 <= months <= MAX_MONTHS:
                    raise ValueError
                values['months'] = months
            except ValueError:
                errors.append(f'The period must be 1 to {MAX_MONTHS} months ({MAX_MONTHS // 12} years).')
        for key, label in cls.LABELS.items():
            raw = params.get(key, '')
            if raw == '':
                continue
            try:
                rate = float(raw)
                if not RATE_LIMITS[0] <= rate <= RATE_LIMITS[1]:
                    raise ValueError
                values[key] = rate
            except ValueError:
                errors.append(f'{label}: enter a rate from {RATE_LIMITS[0]}% to {RATE_LIMITS[1]}% a year.')
        return cls(**values), errors

    def growth(self):
        return {'investment': self.rate_inv, 'stock': self.rate_stock, 'business': self.rate_biz,
                'fixed_asset': self.rate_fa}

    def query(self):
        return urlencode(asdict(self))


def project(base, assumptions, months):
    """Each part and the net worth `months` from now."""
    growth = assumptions.growth()
    values = {part: base[part] * (1 + growth[part] / 100) ** (months / 12) if part in growth else base[part]
              for part in PARTS}
    values['networth'] = sum(values[p] for p in PARTS if p != 'liability') - values['liability']
    return values


def forecast(user, params=None):
    """Everything the page, PDF and email show. `no_data` when there is no record yet."""
    latest = FinancialData.objects.filter(owner=user).order_by('-date').first()
    if latest is None:
        return {'no_data': True}
    rates = usd_rates()
    defaults = Assumptions.defaults(user, rates)
    assumptions, errors = Assumptions.from_params(params or {}, defaults)
    months = assumptions.months
    today = timezone.localdate()

    base = {part: float(getattr(latest, part).amount) for part in PARTS}
    base['networth'] = float(latest.worth.amount)
    end = project(base, assumptions, months)
    gain = end['networth'] - base['networth']
    projected = dict(end, gain=gain,
                     gain_pct=round(gain / base['networth'] * 100, 1) if base['networth'] > 0 else None)

    step = max(1, months // 6)
    milestones = []
    for m in list(range(step, months, step)) + [months]:
        worth = project(base, assumptions, m)['networth']
        milestones.append({'date': add_months(today, m).strftime('%b %Y'), 'months': m,
                           'networth': worth, 'gain': worth - base['networth'],
                           'pct': round((worth - base['networth']) / base['networth'] * 100, 1)
                           if base['networth'] > 0 else None})

    inv_table = []
    for inv in Investment.objects.filter(owner=user, is_active=True).order_by('start_date'):
        principal, total, so_far = (to_usd(m, rates) for m in (inv.principal, inv.roi(), inv.present_roi()))
        if principal is None:
            continue
        inv_table.append({
            'pk': inv.pk, 'holder': inv.holder, 'principal': inv.principal, 'rate': inv.rate,
            'maturity': inv.maturity(), 'due_in_days': inv.due_in_days(),
            'roi_total': float(total.amount), 'roi_remaining': float((total - so_far).amount),
            'total_maturity': float((principal + total).amount)})

    history = FinancialData.objects.filter(owner=user, date__date__gte=datetime.date(today.year, 1, 1)).order_by('date')
    chart = {
        'actual': [[timezone.localtime(fd.date).strftime('%Y-%m-%d'), float(fd.worth.amount)] for fd in history],
        'projected': [[today.strftime('%Y-%m-%d'), base['networth']]]
                     + [[add_months(today, m).strftime('%Y-%m-%d'), project(base, assumptions, m)['networth']]
                        for m in range(1, months + 1)],
    }
    return {
        'assumptions': assumptions, 'defaults': defaults, 'errors': errors, 'query': assumptions.query(),
        'currency': str(latest.worth.currency), 'as_of': latest.date,
        'report_date': today, 'start_date': today, 'end_date': add_months(today, months), 'months': months,
        'growth_rates': assumptions.growth(), 'avg_inv_rate': assumptions.rate_inv,
        'current': base, 'projected': projected,
        'changes': {part: end[part] - base[part] for part in PARTS}, 'milestones': milestones, 'inv_table': inv_table,
        'chart': chart,
    }
