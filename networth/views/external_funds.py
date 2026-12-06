from decimal import Decimal

from django.db import transaction as db_transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.contrib import messages
from django.utils import timezone
from django.views.generic import FormView, RedirectView, TemplateView
from django.contrib.auth.mixins import LoginRequiredMixin

from djmoney.models.fields import Money

from ..forms import RewardFundForm, InjectFundForm
from ..models import Saving, RewardFund, InjectFund, FinancialData, ExchangeRate


FLOW_SHOW = ('all', 'in', 'out')


def usd_rates():
    """Units of each currency per USD, read once per page."""
    return {r.target_currency: Decimal(str(r.rate)) for r in ExchangeRate.objects.all()}


def to_usd(money, rates):
    rate = rates.get(str(money.currency))
    return Money(money.amount / rate, 'USD') if rate else None


class FundFlowView(LoginRequiredMixin, TemplateView):
    """Money that came into and left the portfolio in a year (Add Funds / Take Out), by
    currency and in USD, with the user's accounts and their actions. `?year=` picks the
    year, `?show=in|out` narrows the history."""
    template_name = 'networth/external_fund.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        this_year = timezone.localdate().year
        years = {d.year for d in InjectFund.objects.filter(owner=user).dates('date', 'year')}
        years |= {d.year for d in RewardFund.objects.filter(owner=user).dates('date', 'year')}
        years.add(this_year)
        year = self.request.GET.get('year', '')
        year = int(year) if year.isdigit() and int(year) in years else this_year
        show = self.request.GET.get('show')
        show = show if show in FLOW_SHOW else 'all'

        rates = usd_rates()
        accounts = list(Saving.objects.filter(owner=user).order_by('value_currency', 'holder'))
        per_account = {a.pk: {'in': Money(0, a.value.currency), 'out': Money(0, a.value.currency)}
                       for a in accounts}

        entries, by_currency = [], {}
        usd = {'in': Money(0, 'USD'), 'out': Money(0, 'USD')}
        for kind, model in (('in', InjectFund), ('out', RewardFund)):
            for fund in (model.objects.filter(owner=user, date__year=year)
                         .select_related('savings_account')):
                currency = str(fund.amount.currency)
                row = by_currency.setdefault(currency, {'in': Money(0, currency), 'out': Money(0, currency)})
                row[kind] += fund.amount
                amount_usd = to_usd(fund.amount, rates)
                if amount_usd is not None:
                    usd[kind] += amount_usd
                totals = per_account.get(fund.savings_account_id)
                if totals is not None and fund.amount.currency == totals[kind].currency:
                    totals[kind] += fund.amount
                if show in ('all', kind):
                    entries.append({'kind': kind, 'date': fund.date, 'amount': fund.amount, 'usd': amount_usd,
                                    'account': fund.savings_account, 'description': fund.description})
        entries.sort(key=lambda e: e['date'], reverse=True)
        for row in by_currency.values():
            row['net'] = row['in'] - row['out']
        usd['net'] = usd['in'] - usd['out']

        for account in accounts:
            account.flow = per_account[account.pk]

        # What was taken out, against how much net worth grew over the year
        growth = None
        records = FinancialData.objects.filter(owner=user, date__year=year).order_by('date')
        if records.count() > 1:
            growth = to_usd(records.last().worth - records.first().worth, rates)
        share = None
        if growth is not None and growth.amount > 0 and usd['out'].amount > 0:
            share = round(usd['out'].amount / growth.amount * 100)

        context.update(
            object_list=accounts, accounts=accounts, entries=entries, by_currency=sorted(by_currency.items()),
            usd=usd, growth=growth, share=share, year=year, years=sorted(years, reverse=True),
            show=show, is_this_year=year == this_year)
        return context


# The old Rewards page is Fund Flow's take-outs.
class RewardFundListView(LoginRequiredMixin, RedirectView):
    def get_redirect_url(self, *args, **kwargs):
        return reverse('networth-external-fund-home') + '?show=out'


class AccountMoveView(LoginRequiredMixin, FormView):
    """Money into or out of one of the user's accounts (`pk`) from outside the portfolio.
    Another user's account is not found."""
    template_name = 'networth/saving_form.html'
    title = explanation = verb = ''

    def get_account(self):
        if not hasattr(self, '_account'):
            self._account = get_object_or_404(Saving, pk=self.kwargs['pk'], owner=self.request.user)
        return self._account

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['account'] = self.get_account()
        return kwargs

    def from_flow(self):
        """Opened from Fund Flow (`?back=flow`): go back there after saving or cancelling."""
        return self.request.GET.get('back') == 'flow'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, explanation=self.explanation, account=self.get_account())
        if self.from_flow():
            context['cancel_url'] = reverse('networth-external-fund-home')
        return context

    def get_success_url(self):
        if self.from_flow():
            return reverse('networth-external-fund-home')
        return reverse('networth-saving-detail', kwargs={'pk': self.get_account().pk})

    def form_valid(self, form):
        account = self.get_account()
        form.instance.savings_account = account
        form.instance.owner = self.request.user
        with db_transaction.atomic():
            form.instance.savings_transaction()
            form.instance.save()
        messages.success(self.request, f'{form.instance.amount} {self.verb} {account.holder}. '
                                       f'Balance is now {account.value}.')
        return super().form_valid(form)


class RewardFundView(AccountMoveView):
    form_class = RewardFundForm
    title = 'Take Out'
    explanation = 'Money you spend or reward yourself with. It leaves your net worth.'
    verb = 'taken out of'


class InjectFundView(AccountMoveView):
    form_class = InjectFundForm
    title = 'Add Funds'
    explanation = 'New money from outside your portfolio, such as salary or a gift. It grows your net worth.'
    verb = 'added to'
