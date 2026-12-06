"""Every ledger entry of the user's portfolio in one list, by year, asset type and search."""
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.paginator import Paginator
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from ..models import (
    SavingsTransaction, InvestmentTransaction, StockTransaction, BusinessTransaction,
    FixedAssetTransaction, BorrowedFundTransaction,
)


class Ledger:
    """One asset type's transaction model: the field that points at the asset, the asset's
    name field, its detail page, and labels for entries without a `kind`."""

    def __init__(self, key, label, model, item, name, url_name, labels=None):
        self.key, self.label, self.model = key, label, model
        self.item, self.name, self.url_name = item, name, url_name
        self.labels = labels or {}

    def queryset(self, user):
        return self.model.objects.filter(user=user).select_related(self.item)

    def search(self, queryset, text):
        return queryset.filter(Q(description__icontains=text) | Q(**{f'{self.item}__{self.name}__icontains': text}))

    def row(self, entry):
        asset = getattr(entry, self.item)
        kind = entry.get_kind_display() if hasattr(entry, 'get_kind_display') else self.labels.get(entry.transaction_type, '')
        return {
            'ledger': self, 'entry': entry, 'timestamp': entry.timestamp, 'kind': kind,
            'asset': getattr(asset, self.name), 'url': reverse(self.url_name, args=[asset.pk]),
            'debit': entry.amount if entry.transaction_type == 'DR' else None,
            'credit': entry.amount if entry.transaction_type == 'CR' else None,
        }


LEDGERS = [
    Ledger('savings', 'Savings', SavingsTransaction, 'savings', 'holder', 'networth-saving-detail',
           {'CR': 'Money in', 'DR': 'Money out'}),
    Ledger('investments', 'Investments', InvestmentTransaction, 'investment', 'holder',
           'networth-investment-detail', {'CR': 'Put in', 'DR': 'Taken out'}),
    Ledger('stocks', 'Stocks', StockTransaction, 'stock', 'holder', 'networth-stock-detail'),
    Ledger('business', 'Business', BusinessTransaction, 'business', 'name', 'networth-business-detail'),
    Ledger('fixed-assets', 'Fixed assets', FixedAssetTransaction, 'fixed_asset', 'name',
           'networth-fixed-asset-detail'),
    Ledger('loans', 'Loans', BorrowedFundTransaction, 'borrowed_fund', 'source', 'networth-liability-detail'),
]


def recent_entries(user, limit=6):
    """The user's latest entries across all asset types, newest first."""
    rows = []
    for ledger in LEDGERS:
        rows += [ledger.row(e) for e in ledger.queryset(user).order_by('-timestamp')[:limit]]
    return sorted(rows, key=lambda r: r['timestamp'], reverse=True)[:limit]


class TransactionListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    """`?year=` (default this year), `?type=` (a ledger key), `?q=` (description or asset name)."""
    template_name = 'networth/transaction_list.html'
    paginate_by = 50

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user, params = self.request.user, self.request.GET
        this_year = timezone.localdate().year

        years = {this_year}
        for ledger in LEDGERS:
            years |= {d.year for d in ledger.queryset(user).dates('timestamp', 'year')}
        year = params.get('year', '')
        year = int(year) if year.isdigit() and int(year) in years else this_year
        chosen = params.get('type', '')
        chosen = chosen if chosen in {l.key for l in LEDGERS} else ''
        text = params.get('q', '').strip()

        rows, counts = [], []
        for ledger in LEDGERS:
            queryset = ledger.queryset(user).filter(timestamp__year=year)
            if text:
                queryset = ledger.search(queryset, text)
            counts.append((ledger, queryset.count()))
            if not chosen or chosen == ledger.key:
                rows += [ledger.row(e) for e in queryset]
        rows.sort(key=lambda r: r['timestamp'], reverse=True)

        page_obj = Paginator(rows, self.paginate_by).get_page(params.get('page'))
        query = params.copy()
        query.pop('page', None)
        context.update(
            ledgers=LEDGERS, counts=counts, total=sum(c for _, c in counts),
            transactions=page_obj.object_list, page_obj=page_obj, is_paginated=page_obj.has_other_pages(),
            year=year, years=sorted(years, reverse=True), chosen=chosen, text=text,
            query=query.urlencode())
        return context
