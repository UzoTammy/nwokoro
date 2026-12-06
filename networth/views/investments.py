import datetime
import decimal

from django.urls import reverse
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, DetailView, UpdateView, FormView
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin

from djmoney.models.fields import Money

from ..locations import LocationChoicesMixin
from ..forms import InvestmentCreateForm, InvestmentUpdateForm, InvestmentRolloverForm, InvestmentTerminationForm
from ..models import Saving, Investment, FinancialData
from ..tools import get_assets_liabilities, ytd_roi


def detail_url(pk):
    return reverse('networth-investment-detail', kwargs={'pk': pk})


class InvestmentCreateView(LocationChoicesMixin, LoginRequiredMixin, FormView):
    """Open an investment. Reached from the list, or from a savings account (`pk`), which is
    then the account it is paid from."""
    form_class = InvestmentCreateForm
    template_name = 'networth/investment_form.html'

    def get_savings_account(self):
        pk = self.kwargs.get('pk')
        return get_object_or_404(Saving, pk=pk, owner=self.request.user) if pk else None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, savings_account=self.get_savings_account())
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title='New Investment', cancel_url=(
            reverse('networth-saving-detail', kwargs={'pk': self.kwargs['pk']}) if self.kwargs.get('pk')
            else reverse('investment-list')),
            explanation='The principal comes out of the savings account you choose.')
        return context

    def get_success_url(self):
        return detail_url(self.investment.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        self.investment = data['savings_account'].create_investment(
            holder=data['holder'], principal=data['principal'], rate=data['rate'], start_date=data['start_date'],
            duration=data['duration'], category=data['category'], host_country=data['host_country'],
            description=data['description'])
        messages.success(self.request, f'{self.investment.principal} invested with {self.investment.holder} '
                                       f'until {self.investment.maturity()}.')
        return super().form_valid(form)


class InvestmentListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'networth/investment_list.html'

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        financial_data = FinancialData.objects.filter(owner=user)
        if financial_data.exists():
            context['fd'] = financial_data.latest('date')

        investments = sorted(get_assets_liabilities(owner=user)['investments'], key=lambda inv: inv.maturity())
        context['investments'] = investments
        context['attention'] = [inv for inv in investments if inv.needs_action()]
        context['to_usd_total'] = sum((inv.to_usd() for inv in investments), Money(0, 'USD'))

        # Per currency: principal, interest so far and value at maturity
        by_currency = {}
        for inv in investments:
            currency = str(inv.principal.currency)
            zero = Money(0, currency)
            row = by_currency.setdefault(currency, {'principal': zero, 'interest': zero, 'at_maturity': zero})
            row['principal'] += inv.principal
            row['interest'] += inv.present_roi()
            row['at_maturity'] += inv.value_at_maturity()
        context['by_currency'] = sorted(by_currency.items())

        # Per institution: USD principal, principal-weighted rate, next maturity
        by_holder = {}
        for inv in investments:
            by_holder.setdefault(inv.holder, []).append(inv)
        holders = []
        for holder, group in by_holder.items():
            weights = [inv.to_usd().amount for inv in group]
            total = sum(weights)
            rate = (sum(decimal.Decimal(str(inv.rate)) * w for inv, w in zip(group, weights)) / total
                    if total else decimal.Decimal(str(group[0].rate)))
            holders.append({'holder': holder, 'count': len(group), 'usd': Money(total, 'USD'),
                            'rate': round(rate, 2), 'next': min(inv.maturity() for inv in group)})
        context['by_holder'] = sorted(holders, key=lambda h: -h['usd'].amount)

        year = datetime.date.today().year
        context['year'] = year
        context['year_roi'] = {k: v for k, v in ytd_roi(user, year).items() if v['principal'].amount > 0}
        context['closed'] = [
            {'investment': inv, 'entry': inv.closing_entry(), 'earned': inv.earned()}
            for inv in Investment.objects.filter(owner=user, is_active=False,
                                                 investment_transactions__transaction_type='DR',
                                                 investment_transactions__timestamp__year=year).distinct()
        ]
        context['closed'].sort(key=lambda row: row['entry'].timestamp, reverse=True)
        return context


class OwnedInvestmentMixin:
    """For views on one investment (`pk`): only the owner's is found; anyone else gets a 404.
    Actions are refused once it is closed."""
    title = explanation = ''
    danger = False

    def get_investment(self):
        if not hasattr(self, '_investment'):
            self._investment = get_object_or_404(Investment, pk=self.kwargs['pk'], owner=self.request.user)
        return self._investment

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not self.get_investment().is_active:
            messages.error(request, 'This investment is already closed.')
            return redirect(detail_url(self.kwargs['pk']))
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(investment=self.get_investment(), user=self.request.user)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, explanation=self.explanation, danger=self.danger,
                       investment=self.get_investment(), cancel_url=detail_url(self.kwargs['pk']))
        return context


class InvestmentDetailView(LoginRequiredMixin, DetailView):
    model = Investment

    def get_queryset(self):
        return Investment.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['ledger'] = self.object.ledger()
        if not self.object.is_active:
            context['closing_entry'] = self.object.closing_entry()
            context['earned'] = self.object.earned()
        return context


class InvestmentUpdateView(LocationChoicesMixin, LoginRequiredMixin, UpdateView):
    model = Investment
    form_class = InvestmentUpdateForm
    template_name = 'networth/investment_form.html'

    def get_queryset(self):
        return Investment.objects.filter(owner=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title='Edit Details', investment=self.object, cancel_url=detail_url(self.object.pk),
                       explanation='For corrections. To start a new term, roll it over instead.')
        return context

    def get_success_url(self):
        return detail_url(self.object.pk)

    def form_valid(self, form):
        messages.success(self.request, f'{form.instance.holder} updated.')
        return super().form_valid(form)


class InvestmentRolloverView(LoginRequiredMixin, OwnedInvestmentMixin, FormView):
    form_class = InvestmentRolloverForm
    template_name = 'networth/investment_form.html'
    title = 'Roll Over'
    explanation = ('Closes this term, counting its interest as earned, and starts a new one with the '
                   'same institution.')

    def get_success_url(self):
        return detail_url(self.new.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        reinvest = data['option'] == 'PI'
        self.new = self.get_investment().rollover(
            data['start_date'], data['rate'], data['duration'], data['interest'], reinvest_interest=reinvest,
            savings_account=None if reinvest else data['savings_account'])
        paid = '' if reinvest else f", interest of {data['interest']} paid into {data['savings_account'].holder}"
        messages.success(self.request, f'Rolled over: {self.new.principal} at {self.new.rate}% '
                                       f'until {self.new.maturity()}{paid}.')
        return super().form_valid(form)


class InvestmentTerminationView(LoginRequiredMixin, OwnedInvestmentMixin, FormView):
    form_class = InvestmentTerminationForm
    template_name = 'networth/investment_form.html'
    title = 'Close Investment'
    explanation = 'Pays the money into savings and closes the investment. Use this at maturity or to cash out early.'
    danger = True

    def get_success_url(self):
        return detail_url(self.kwargs['pk'])

    def form_valid(self, form):
        data = form.cleaned_data
        investment = self.get_investment()
        investment.terminate(data['amount'], data['savings_account'], data['timestamp'])
        messages.success(self.request, f"{investment.holder} closed: {data['amount']} paid into "
                                       f"{data['savings_account'].holder}, earning {investment.earned()}.")
        return super().form_valid(form)
