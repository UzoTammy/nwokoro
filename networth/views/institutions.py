"""Where the user's money sits: savings, open investments and stock holdings per institution."""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse
from django.views.generic import TemplateView

from djmoney.models.fields import Money

from ..models import Saving, Investment, Stock
from ..tools import usd_rates, to_usd

TYPES = ('Savings', 'Investments', 'Stocks')


def holdings(user):
    """(institution, type, item) for everything the user holds now, with its current value."""
    for saving in Saving.objects.filter(owner=user):
        yield saving.holder, 'Savings', {
            'label': saving.category, 'value': saving.value, 'matures': None,
            'url': reverse('networth-saving-detail', args=[saving.pk])}
    for inv in Investment.objects.filter(owner=user, is_active=True):
        yield inv.holder, 'Investments', {
            'label': f'{inv.category} at {inv.rate}%', 'value': inv.principal + inv.present_roi(),
            'principal': inv.principal, 'matures': inv.maturity(),
            'url': reverse('networth-investment-detail', args=[inv.pk])}
    for stock in Stock.objects.filter(owner=user, date_sold__isnull=True):
        yield stock.holder, 'Stocks', {
            'label': f'{stock.stock_type}, {stock.units} units', 'value': stock.value(), 'matures': None,
            'url': reverse('networth-stock-detail', args=[stock.pk])}


class InstitutionReportView(LoginRequiredMixin, TemplateView):
    """Institutions largest first, each with its share of the total and what is held there.
    Names that differ only in case or spacing are one institution."""
    template_name = 'networth/institution.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rates = usd_rates()
        groups, type_totals = {}, {t: Money(0, 'USD') for t in TYPES}
        for holder, kind, item in holdings(self.request.user):
            if not item['value'].amount:
                continue
            name = ' '.join(holder.split())
            group = groups.setdefault(name.casefold(), {
                'name': name, 'usd': Money(0, 'USD'), 'native': {}, 'items': [],
                'types': {t: Money(0, 'USD') for t in TYPES}, 'unpriced': False})
            item['kind'] = kind
            item['usd'] = to_usd(item['value'], rates)
            group['items'].append(item)
            currency = str(item['value'].currency)
            group['native'][currency] = group['native'].get(currency, Money(0, currency)) + item['value']
            if item['usd'] is None:
                group['unpriced'] = True
                continue
            group['usd'] += item['usd']
            group['types'][kind] += item['usd']
            type_totals[kind] += item['usd']

        total = sum((g['usd'] for g in groups.values()), Money(0, 'USD'))
        institutions = sorted(groups.values(), key=lambda g: -g['usd'].amount)
        for group in institutions:
            group['share'] = round(group['usd'].amount / total.amount * 100, 1) if total.amount else None
            group['native'] = [group['native'][c] for c in sorted(group['native'])]
            group['types'] = [(t, v) for t, v in group['types'].items() if v.amount]
            group['items'].sort(key=lambda i: (TYPES.index(i['kind']), -(i['usd'] or Money(0, 'USD')).amount))
            maturities = [i['matures'] for i in group['items'] if i['matures']]
            group['next_maturity'] = min(maturities) if maturities else None

        context.update(
            institutions=institutions, total=total,
            type_totals=[(t, v) for t, v in type_totals.items() if v.amount],
            largest=institutions[0] if institutions else None)
        return context
