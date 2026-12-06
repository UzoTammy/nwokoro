"""Net worth over time, from the daily FinancialData records."""
import datetime
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.utils import timezone
from django.views.generic import TemplateView

from ..models import FinancialData

# Records before this date are incomplete; the annual report starts there too.
HISTORY_START = datetime.date(2025, 1, 29)
RANGES = [('3m', '3 months'), ('1y', '1 year'), ('ytd', 'This year'), ('all', 'All')]
PARTS = [('savings', 'Savings'), ('investment', 'Investments'), ('stock', 'Stocks'),
         ('business', 'Business'), ('fixed_asset', 'Fixed assets'), ('liability', 'Liabilities')]


def percent(change, base):
    """`change` as a percentage of `base`, or None when base is zero or negative."""
    if base.amount <= 0:
        return None
    return (change.amount / base.amount * 100).quantize(Decimal('0.1'))


def change_between(first, last):
    change = last.worth - first.worth
    return {'from': first, 'to': last, 'change': change, 'pct': percent(change, first.worth)}


class NetworthHistoryView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    """`?range=` 3m, 1y, ytd or all (default) sets the chart and the change card; the
    peak and the year and quarter tables always cover the whole history."""
    template_name = 'networth/networth_history.html'

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        chosen = self.request.GET.get('range')
        chosen = chosen if chosen in dict(RANGES) else 'all'
        context.update(ranges=RANGES, chosen=chosen, range_label=dict(RANGES)[chosen])

        records = FinancialData.objects.filter(owner=self.request.user, date__date__gte=HISTORY_START)
        latest = records.order_by('date').last()
        if latest is None:
            context['no_data'] = True
            return context
        # Amounts can only be compared in one currency: the latest record's
        records = list(records.filter(worth_currency=latest.worth.currency).order_by('date'))

        today = timezone.localdate()
        since = {'3m': today - relativedelta(months=3), '1y': today - relativedelta(years=1),
                 'ytd': datetime.date(today.year, 1, 1)}.get(chosen)
        shown = [r for r in records if since is None or timezone.localtime(r.date).date() >= since] or records[-1:]

        peak = max(records, key=lambda r: r.worth.amount)
        low = min(shown, key=lambda r: r.worth.amount)
        below_peak = latest.worth - peak.worth

        years = {}
        for record in records:
            years.setdefault(timezone.localtime(record.date).year, []).append(record)
        by_year = [dict(change_between(rows[0], rows[-1]), year=year,
                        peak=max(rows, key=lambda r: r.worth.amount), partial=year == today.year)
                   for year, rows in sorted(years.items(), reverse=True)]

        quarters = {}
        for record in records:   # oldest first, so each quarter keeps its last record
            local = timezone.localtime(record.date)
            quarters[(local.year, (local.month - 1) // 3 + 1)] = record
        by_quarter = [{'label': f'Q{q} {y}', 'record': r,
                       'parts': [getattr(r, field) for field, _ in PARTS]}
                      for (y, q), r in sorted(quarters.items(), reverse=True)]

        context.update(
            latest=latest, first_shown=shown[0], peak=peak, low=low,
            period=change_between(shown[0], latest),
            below_peak=below_peak, below_peak_pct=percent(below_peak, peak.worth),
            by_year=by_year, by_quarter=by_quarter, parts=[label for _, label in PARTS],
            currency=str(latest.worth.currency), record_count=len(records),
            chart_data={'dates': [timezone.localtime(r.date).strftime('%Y-%m-%d') for r in shown],
                        'worths': [float(r.worth.amount) for r in shown]})
        return context
