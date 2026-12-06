from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView, DetailView, UpdateView, FormView

from djmoney.money import Money

from ..forms import (LiabilityCreateForm, LiabilityUpdateForm, LiabilityRepayForm, LiabilityBorrowMoreForm,
                     LiabilityChargeForm, LiabilityForgiveForm, LiabilityReverseForm)
from ..locations import LocationChoicesMixin
from ..models import BorrowedFund, Saving
from ..tools import get_value


def detail_url(pk):
    return reverse('networth-liability-detail', kwargs={'pk': pk})


class OwnedLoanMixin:
    """For views on one loan (`pk` in the URL): only the owner's loan is found; anyone
    else gets a 404."""

    def get_loan(self):
        if not hasattr(self, '_loan'):
            self._loan = get_object_or_404(BorrowedFund, pk=self.kwargs['pk'], owner=self.request.user)
        return self._loan


class LiabilityActionView(LoginRequiredMixin, OwnedLoanMixin, FormView):
    """A form that changes a loan. Subclasses set `title` and `perform(loan, data)`, which
    returns the success message or raises ValueError. Settled loans are refused unless
    `allow_settled`."""
    template_name = 'networth/liability_form.html'
    title = ''
    allow_settled = False

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            refusal = self.refusal(self.get_loan())
            if refusal:
                messages.error(request, refusal)
                return redirect(detail_url(self.kwargs['pk']))
        return super().dispatch(request, *args, **kwargs)

    def refusal(self, loan):
        if not loan.is_active and not self.allow_settled:
            return f'The loan from {loan.source} is settled.'
        return None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(loan=self.get_loan(), user=self.request.user)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, loan=self.get_loan())
        return context

    def get_success_url(self):
        return detail_url(self.kwargs['pk'])

    def form_valid(self, form):
        try:
            message = self.perform(self.get_loan(), form.cleaned_data)
        except ValueError as error:     # e.g. the account can't cover it any more
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, message)
        return super().form_valid(form)


class LiabilityListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'networth/liability_list.html'

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        loans = BorrowedFund.objects.filter(owner=self.request.user)
        active = loans.filter(is_active=True).order_by('terminal_date')

        context['loans'] = active
        context['totals'] = get_value(active.order_by(), 'liability')   # ordering would defeat DISTINCT
        context['to_usd_total'] = sum((loan.to_usd() for loan in active), Money(0, 'USD'))
        context['attention'] = [loan for loan in active if loan.is_overdue() or loan.is_due_soon()]
        context['settled'] = loans.filter(is_active=False).order_by('-terminal_date')
        return context


class LiabilityCreateView(LocationChoicesMixin, LoginRequiredMixin, FormView):
    """Borrow money. Reached from the list, or with a savings account (`pk`) already chosen."""
    form_class = LiabilityCreateForm
    template_name = 'networth/liability_form.html'

    def get_savings_account(self):
        pk = self.kwargs.get('pk')
        return get_object_or_404(Saving, pk=pk, owner=self.request.user) if pk else None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, savings_account=self.get_savings_account())
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Record a Loan'
        return context

    def get_success_url(self):
        return detail_url(self.loan.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            self.loan = BorrowedFund.take(
                owner=self.request.user, source=data['source'], amount=data['borrowed_amount'],
                settlement_amount=data['settlement_amount'], date=data['date'], terminal_date=data['terminal_date'],
                host_country=data['host_country'], savings_account=data['savings_account'],
                description=data['description'])
        except ValueError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, f"{data['borrowed_amount']} borrowed from {self.loan.source} into "
                                       f"{data['savings_account'].holder}; {self.loan.settlement_amount} to repay.")
        return super().form_valid(form)


class LiabilityDetailView(LoginRequiredMixin, DetailView):
    model = BorrowedFund
    template_name = 'networth/liability_detail.html'

    def get_queryset(self):
        return BorrowedFund.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        loan = self.object
        ledger = loan.ledger()
        context.update(ledger=ledger, reversible=loan.reversible_entry(), totals=loan.totals(),
                       repaid_pct=loan.repaid_pct(), settled_on=loan.settled_on())
        # Older loans may have been edited directly, so the ledger may not add up
        expected = ledger[-1]['owed'] if ledger else Money(0, loan.settlement_amount.currency)
        context['unaccounted'] = abs(loan.settlement_amount - expected)
        return context


class LiabilityUpdateView(LocationChoicesMixin, LoginRequiredMixin, UpdateView):
    model = BorrowedFund
    template_name = 'networth/liability_form.html'
    form_class = LiabilityUpdateForm

    def get_queryset(self):
        return BorrowedFund.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title='Edit Details', loan=self.object)
        return context

    def get_success_url(self):
        return detail_url(self.object.pk)

    def form_valid(self, form):
        messages.success(self.request, 'Loan details updated.')
        return super().form_valid(form)


class LiabilityRepayView(LiabilityActionView):
    form_class = LiabilityRepayForm
    title = 'Repay'

    def perform(self, loan, data):
        loan.repay(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        if not loan.is_active:
            return f"{data['amount']} repaid from {data['savings_account'].holder}. The loan from {loan.source} is settled."
        return f"{data['amount']} repaid from {data['savings_account'].holder}. {loan.settlement_amount} is still owed."


class LiabilityBorrowMoreView(LiabilityActionView):
    form_class = LiabilityBorrowMoreForm
    title = 'Borrow More'

    def perform(self, loan, data):
        loan.borrow_more(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        return f"{data['amount']} more borrowed into {data['savings_account'].holder}. {loan.settlement_amount} is owed."


class LiabilityChargeView(LiabilityActionView):
    form_class = LiabilityChargeForm
    title = 'Add Interest or a Charge'

    def perform(self, loan, data):
        loan.add_charge(data['amount'], data['timestamp'], data['reason'])
        return f"{data['amount']} added. {loan.settlement_amount} is owed."


class LiabilityForgiveView(LiabilityActionView):
    form_class = LiabilityForgiveForm
    title = 'Record an Amount Forgiven'

    def perform(self, loan, data):
        loan.forgive(data['amount'], data['timestamp'], data['reason'])
        if not loan.is_active:
            return f"{data['amount']} forgiven. The loan from {loan.source} is settled."
        return f"{data['amount']} forgiven. {loan.settlement_amount} is still owed."


class LiabilityReverseView(LiabilityActionView):
    """Undo the loan's latest entry with an equal and opposite one. Allowed on a settled
    loan, to undo the payment that settled it."""
    form_class = LiabilityReverseForm
    allow_settled = True

    def refusal(self, loan):
        self.entry = loan.reversible_entry()
        if self.entry is None or self.entry.pk != self.kwargs['entry_pk']:
            return 'Only the latest entry can be reversed, and not the original borrowing.'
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

    def perform(self, loan, data):
        loan.reverse_entry(self.entry, data['timestamp'], data['reason'])
        return f'{self.entry.get_kind_display()} of {self.entry.amount} reversed. {loan.settlement_amount} is owed.'
