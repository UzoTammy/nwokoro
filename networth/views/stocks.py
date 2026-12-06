from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db import transaction as db_transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView, DetailView, UpdateView, FormView

from djmoney.money import Money

from ..forms import (StockCreateForm, StockUpdateForm, StockBuyForm, StockSellForm, StockDividendForm,
                     StockPriceForm, StockReverseForm, StockPricesForm)
from ..locations import LocationChoicesMixin
from ..models import Saving, Stock
from ..tools import get_value


def detail_url(pk):
    return reverse('networth-stock-detail', kwargs={'pk': pk})


class OwnedStockMixin:
    """For views on one holding (`pk` in the URL): only the owner's holding is found;
    anyone else gets a 404."""

    def get_stock(self):
        if not hasattr(self, '_stock'):
            self._stock = get_object_or_404(Stock, pk=self.kwargs['pk'], owner=self.request.user)
        return self._stock


class StockActionView(LoginRequiredMixin, OwnedStockMixin, FormView):
    """A form that changes a holding. Subclasses set `title` and `perform(stock, data)`,
    which returns the success message or raises ValueError. Sold holdings are refused
    unless `allow_sold`."""
    template_name = 'networth/stock_form.html'
    title = ''
    allow_sold = False

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            refusal = self.refusal(self.get_stock())
            if refusal:
                messages.error(request, refusal)
                return redirect(detail_url(self.kwargs['pk']))
        return super().dispatch(request, *args, **kwargs)

    def refusal(self, stock):
        if not stock.is_active() and not self.allow_sold:
            return f'{stock} has been sold.'
        return None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(stock=self.get_stock(), user=self.request.user)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, stock=self.get_stock())
        return context

    def get_success_url(self):
        return detail_url(self.kwargs['pk'])

    def form_valid(self, form):
        try:
            message = self.perform(self.get_stock(), form.cleaned_data)
        except ValueError as error:     # e.g. the account can't cover it any more
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, message)
        return super().form_valid(form)


class StockListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'networth/stock_list.html'

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        owned = Stock.objects.filter(owner=self.request.user)
        active = owned.filter(date_sold__isnull=True).order_by('unit_cost_currency', 'holder', 'stock_type')
        year = timezone.localdate().year

        context['stocks'] = active
        context['totals'] = get_value(active.order_by(), 'stock')   # ordering would defeat DISTINCT
        context['to_usd_total'] = sum((stock.to_usd() for stock in active), Money(0, 'USD'))

        # Per currency: cost, value, gain, and this year's dividends and realised gains
        by_currency = {}
        for stock in owned:
            currency = stock.unit_cost.currency
            zero = Money(0, currency)
            row = by_currency.setdefault(str(currency), {'cost': zero, 'value': zero, 'dividends': zero,
                                                         'realised': zero})
            if stock.is_active():
                row['cost'] += stock.cost()
                row['value'] += stock.value()
            income = stock.income(year)
            row['dividends'] += income['dividends']
            row['realised'] += income['realised']
        for row in by_currency.values():
            row['gain'] = row['value'] - row['cost']
        context['by_currency'] = sorted(by_currency.items())
        context['year'] = str(year)
        context['sold'] = owned.filter(date_sold__isnull=False).order_by('-date_sold')
        return context


class StockCreateView(LocationChoicesMixin, LoginRequiredMixin, FormView):
    """Add a holding. Reached from the list, or from a savings account (`pk`), which is
    then the account it is paid from."""
    form_class = StockCreateForm
    template_name = 'networth/stock_form.html'

    def get_savings_account(self):
        pk = self.kwargs.get('pk')
        return get_object_or_404(Saving, pk=pk, owner=self.request.user) if pk else None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, savings_account=self.get_savings_account())
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Add a Holding'
        return context

    def get_success_url(self):
        return detail_url(self.stock.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            self.stock = Stock.acquire(
                owner=self.request.user, holder=data['holder'], stock_type=data['stock_type'], units=data['units'],
                price=data['unit_cost'], date=data['date_bought'], host_country=data['host_country'],
                description=data['description'], savings_account=data['savings_account'])
        except ValueError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        source = f"paid from {data['savings_account'].holder}" if data['savings_account'] else 'recorded as owned'
        messages.success(self.request, f'{self.stock}: {self.stock.units} units worth {self.stock.value()}, {source}.')
        return super().form_valid(form)


class StockDetailView(LoginRequiredMixin, DetailView):
    model = Stock
    template_name = 'networth/stock_detail.html'

    def get_queryset(self):
        return Stock.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        stock = self.object
        year = timezone.localdate().year
        ledger = stock.ledger()
        context.update(ledger=ledger, reversible=stock.reversible_entry(), year=str(year),
                       income_year=stock.income(year), income_all=stock.income(), price_date=stock.price_date())
        # Older holdings may have been edited directly, so the ledger may not add up
        context['unaccounted'] = bool(ledger) and ledger[-1]['units'] != stock.units
        return context


class StockUpdateView(LocationChoicesMixin, LoginRequiredMixin, UpdateView):
    model = Stock
    form_class = StockUpdateForm
    template_name = 'networth/stock_form.html'

    def get_queryset(self):
        return Stock.objects.filter(owner=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title='Edit Details', stock=self.object)
        return context

    def get_success_url(self):
        return detail_url(self.object.pk)

    def form_valid(self, form):
        messages.success(self.request, f'{form.instance} updated.')
        return super().form_valid(form)


class StockBuyView(StockActionView):
    form_class = StockBuyForm
    title = 'Buy More'

    def perform(self, stock, data):
        stock.buy(data['units'], data['price'], data['savings_account'], data['timestamp'], data['description'])
        return (f"{data['units']} units bought at {data['price']} from {data['savings_account'].holder}. "
                f"Now {stock.units} units at an average cost of {stock.unit_cost}.")


class StockSellView(StockActionView):
    form_class = StockSellForm
    title = 'Sell'

    def perform(self, stock, data):
        gain = stock.sell(data['units'], data['proceeds'], data['savings_account'], data['timestamp'],
                          data['description'])
        outcome = f'a gain of {gain}' if gain.amount > 0 else f'a loss of {-gain}' if gain.amount < 0 else 'no gain or loss'
        left = f'{stock.units} units left' if stock.units else 'the holding is closed'
        return f"{data['units']} units sold for {data['proceeds']}, {outcome} on their cost; {left}."


class StockDividendView(StockActionView):
    form_class = StockDividendForm
    title = 'Record a Dividend'

    def perform(self, stock, data):
        stock.add_dividend(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        return f"Dividend of {data['amount']} paid into {data['savings_account'].holder}."


class StockPriceView(StockActionView):
    form_class = StockPriceForm
    title = 'Update Price'

    def perform(self, stock, data):
        change = stock.update_price(data['price'], data['timestamp'])
        return f"Price set to {data['price']}; value {'up' if change.amount > 0 else 'down'} {abs(change)} to {stock.value()}."


class StockReverseView(StockActionView):
    """Undo the holding's latest entry with an equal and opposite one. Allowed on a sold
    holding, to undo the sale that closed it."""
    form_class = StockReverseForm
    allow_sold = True

    def refusal(self, stock):
        self.entry = stock.reversible_entry()
        if self.entry is None or self.entry.pk != self.kwargs['entry_pk']:
            return 'Only the latest entry can be reversed, and not the first purchase.'
        return None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['entry'] = self.entry
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = f'Reverse: {self.entry.get_kind_display()} of {self.entry.amount}'
        context['entry'] = self.entry
        return context

    def perform(self, stock, data):
        stock.reverse_entry(self.entry, data['timestamp'], data['reason'])
        return f'{self.entry.get_kind_display()} of {self.entry.amount} reversed.'


class StockPricesView(LoginRequiredMixin, FormView):
    """Update the price of every holding at once."""
    form_class = StockPricesForm
    template_name = 'networth/stock_form.html'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['stocks'] = (Stock.objects.filter(owner=self.request.user, date_sold__isnull=True)
                            .order_by('unit_cost_currency', 'holder', 'stock_type'))
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Update Prices'
        return context

    def form_valid(self, form):
        changes = form.changed_prices()
        with db_transaction.atomic():
            for stock, price in changes:
                stock.update_price(price, form.cleaned_data['timestamp'])
        if changes:
            messages.success(self.request, f'{len(changes)} price{"s" if len(changes) != 1 else ""} updated.')
        else:
            messages.info(self.request, 'No prices changed.')
        return redirect('stock-list')
