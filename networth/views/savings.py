from django.urls import reverse
from django.contrib import messages
from django.db.models.aggregates import Max
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.generic import TemplateView, CreateView, DetailView, UpdateView, FormView
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin

from djmoney.models.fields import Money

from ..locations import LocationChoicesMixin
from ..forms import SavingForm, SavingFormUpdate, ConversionForm, SavingsCounterTransferForm
from ..models import Saving, FinancialData
from ..tools import get_assets_liabilities


def detail_url(pk):
    return reverse('networth-saving-detail', kwargs={'pk': pk})


class SourceAccountMixin:
    """Transfer and Convert: `?from=<pk>` (one of the user's accounts) preselects where the
    money comes from, and Cancel goes back to that account."""

    def get_source(self):
        if not hasattr(self, '_source'):
            pk = self.request.GET.get('from')
            self._source = (Saving.objects.filter(owner=self.request.user, pk=pk).first()
                            if pk and pk.isdigit() else None)
        return self._source

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, source=self.get_source())
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, explanation=self.explanation, account=self.get_source())
        return context


class SavingListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'networth/saving_list.html'

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        financial_data = FinancialData.objects.filter(owner=self.request.user)
        if financial_data.exists():
            fd = financial_data.latest('date')
            context['fd'] = fd
            if fd.worth.amount > 0:
                context['savings_pct'] = round((fd.savings.amount / fd.worth.amount) * 100, 1)

        savings = list(get_assets_liabilities(owner=self.request.user)['savings']
                       .annotate(last_transaction=Max('savings_transactions__timestamp'))
                       .order_by('value_currency', '-value'))
        context['savings'] = savings
        context['to_usd_total'] = sum((s.to_usd() for s in savings), Money(0, 'USD'))

        # Per currency: the balance in that currency and what it is worth in USD
        by_currency = {}
        for saving in savings:
            currency = str(saving.value.currency)
            row = by_currency.setdefault(currency, {'balance': Money(0, currency), 'usd': Money(0, 'USD'), 'count': 0})
            row['balance'] += saving.value
            row['usd'] += saving.to_usd()
            row['count'] += 1
        context['by_currency'] = sorted(by_currency.items())

        # Per bank or institution, in USD, largest first
        by_holder = {}
        for saving in savings:
            by_holder[saving.holder] = by_holder.get(saving.holder, Money(0, 'USD')) + saving.to_usd()
        context['by_holder'] = sorted(((h, v) for h, v in by_holder.items() if v.amount > 0),
                                      key=lambda item: -item[1].amount)
        return context


class SavingCreateView(LocationChoicesMixin, LoginRequiredMixin, CreateView):
    model = Saving
    form_class = SavingForm
    template_name = 'networth/saving_form.html'
    extra_context = {'title': 'Open a Savings Account',
                     'explanation': 'Record an account with the balance it holds today.'}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_success_url(self):
        return detail_url(self.object.pk)

    def form_valid(self, form):
        form.instance.owner = self.request.user
        response = super().form_valid(form)
        messages.success(self.request, f'{self.object.holder} {self.object.category} opened with {self.object.value}.')
        return response


class SavingDetailView(LoginRequiredMixin, DetailView):
    model = Saving
    LEDGER_ROWS = 25

    def get_queryset(self):
        return Saving.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        account = self.object
        year = timezone.localdate().year
        context['ledger'] = account.ledger(limit=self.LEDGER_ROWS)
        context['more_entries'] = account.savings_transactions.count() > self.LEDGER_ROWS
        context['year'] = year
        context['flows'] = account.flows(year)
        context['same_currency'] = (Saving.objects.filter(owner=self.request.user, value_currency=account.value_currency)
                                    .exclude(pk=account.pk).exists())
        context['other_currency'] = (Saving.objects.filter(owner=self.request.user)
                                     .exclude(value_currency=account.value_currency).exists())
        return context


class SavingUpdateView(LocationChoicesMixin, LoginRequiredMixin, UpdateView):
    model = Saving
    form_class = SavingFormUpdate
    template_name = 'networth/saving_form.html'

    def get_queryset(self):
        return Saving.objects.filter(owner=self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title='Edit Details', account=self.object,
                       explanation='The balance only changes when money moves in or out.')
        return context

    def get_success_url(self):
        return detail_url(self.object.pk)

    def form_valid(self, form):
        messages.success(self.request, f'{form.instance.holder} updated.')
        return super().form_valid(form)


class SavingsConversionView(LoginRequiredMixin, SourceAccountMixin, FormView):
    form_class = ConversionForm
    template_name = 'networth/saving_form.html'
    title = 'Convert Currency'
    explanation = 'Change money from one account into another account in a different currency.'

    def get_success_url(self):
        return detail_url(self.source.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        self.source = data['source_account']
        receiver = data['receiver_account']
        self.source.convert_fund(receiver, data['amount'], data['converted_amount'], data['timestamp'])
        messages.success(self.request, f"{data['amount']} from {self.source.holder} converted to "
                                       f"{data['converted_amount']} in {receiver.holder}.")
        return super().form_valid(form)


class SavingsCounterTransferView(LoginRequiredMixin, SourceAccountMixin, FormView):
    form_class = SavingsCounterTransferForm
    template_name = 'networth/saving_form.html'
    title = 'Transfer'
    explanation = 'Move money between two of your accounts in the same currency.'

    def get_success_url(self):
        return detail_url(self.donor.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        self.donor, receiver = data['donor_account'], data['receiver_account']
        receiver.fund_transfer(self.donor, data['amount'], data['date'])
        messages.success(self.request, f"{data['amount']} moved from {self.donor.holder} to {receiver.holder}.")
        return super().form_valid(form)
