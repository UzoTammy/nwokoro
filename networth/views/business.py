from django.urls import reverse_lazy, reverse
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, DetailView, UpdateView, FormView
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin

from ..locations import LocationChoicesMixin
from ..forms import (BusinessCreateForm, BusinessUpdateForm, BusinessLiquidateForm, BusinessWithdrawForm,
                     BusinessInjectForm, BusinessRevalueForm, BusinessPlowBackForm, BusinessDistributeForm,
                     BusinessReverseForm, ReCapitalizeForm)
from djmoney.money import Money

from ..models import Saving, Business, FinancialData
from ..tools import get_assets_liabilities, get_value


class OwnedBusinessMixin:
    """For views on one business (`pk` in the URL): only the owner's business is found;
    anyone else gets a 404."""

    def get_business(self):
        if not hasattr(self, '_business'):
            self._business = get_object_or_404(Business, pk=self.kwargs['pk'], owner=self.request.user)
        return self._business

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['business'] = self.get_business()
        kwargs['user'] = self.request.user
        return kwargs


class OpenBusinessMixin(OwnedBusinessMixin):
    """For actions that change a business: a liquidated business is closed, so its page
    sends you back to the business with an error."""

    def get(self, request, *args, **kwargs):
        return self.refuse_if_closed() or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self.refuse_if_closed() or super().post(request, *args, **kwargs)

    def refuse_if_closed(self):
        business = self.get_business()
        if not business.is_active:
            messages.error(self.request, f'{business.name} has already been liquidated.')
            return redirect('networth-business-detail', pk=business.pk)
        return None


class BusinessListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'networth/business_list.html'

    def test_func(self):
        if self.request.user.is_staff:
            return True
        return False

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        financial_data = FinancialData.objects.filter(owner=self.request.user)
        if financial_data.exists():
            fd = financial_data.latest('date')
            context['fd'] = fd

        business = get_assets_liabilities(owner=self.request.user)['business']
        context['business'] = business.order_by('unit_cost_currency')
        context['business_total'] = get_value(business, 'business')
        context['to_usd_total'] = sum(biz.to_usd() for biz in business)
        context['closed'] = (Business.objects.filter(owner=self.request.user, is_active=False)
                             .select_related('next_year').order_by('name', '-date'))
        return context


class BusinessCreateView(LocationChoicesMixin, LoginRequiredMixin, FormView):
    form_class = BusinessCreateForm
    template_name = 'networth/business_form.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Establish a Business'
        return context

    def get_savings_account(self):
        # The business is funded from the savings account in the URL, which must be the user's own
        if not hasattr(self, '_savings_account'):
            self._savings_account = get_object_or_404(Saving, pk=self.kwargs['pk'], owner=self.request.user)
        return self._savings_account

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['savings_account'] = self.get_savings_account()
        return kwargs

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.business.pk})

    def form_valid(self, form):
        data = form.cleaned_data
        self.business = self.get_savings_account().create_business(
            name=data['name'],
            shares=data['shares'],
            unit_cost=data['unit_cost'],
            date=data['date'],
            host_country=data['host_country'],
        )
        messages.success(self.request, f'{self.business.name} started with capital of {self.business.capital()}.')
        return super().form_valid(form)


class BusinessDetailView(LoginRequiredMixin, DetailView):
    model = Business

    def get_queryset(self):
        return Business.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        business = self.object
        ledger = business.ledger()
        context['ledger'] = ledger
        context['reversible'] = business.reversible_entry()

        # What the ledger says the capital should be vs. what it is (older entries may be
        # missing, or capital may have been edited directly in the past)
        expected = ledger[-1]['capital'] if ledger else Money(0, business.unit_cost.currency)
        actual = business.capital() if business.is_active else Money(0, business.unit_cost.currency)
        context['unaccounted'] = abs(actual - expected)

        periods = business.periods()
        context['current_period'] = periods[-1] if periods else None
        history = business.history()
        context['history'] = history if len(history) > 1 else None
        if history:
            context['history_earnings'] = sum((p.earnings for p in history[1:]), history[0].earnings)

        context['next_year'] = getattr(business, 'next_year', None)
        context['can_recapitalize'] = business.recapitalize_refusal() is None
        return context


class BusinessUpdateView(LocationChoicesMixin, LoginRequiredMixin, UpdateView):
    model = Business
    form_class = BusinessUpdateForm

    def get_queryset(self):
        return Business.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Update Business'
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.object.pk})

    def form_valid(self, form):
        messages.success(self.request, f'{form.instance.name} updated.')
        return super().form_valid(form)


class BusinessLiquidateView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    template_name = 'networth/liquidate_form.html'
    form_class = BusinessLiquidateForm

    success_url = reverse_lazy('business-list')

    def form_valid(self, form):
        business = self.get_business()
        amount = business.liquidate(**form.cleaned_data)
        messages.success(self.request,
                         f"{business.name} liquidated: {amount} paid into {form.cleaned_data['savings_account']}.")
        return super().form_valid(form)


class BusinessWithdrawView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    template_name = 'networth/business_form.html'
    form_class = BusinessWithdrawForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Withdraw Capital'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.kwargs['pk']})

    def form_valid(self, form):
        business = self.get_business()
        data = form.cleaned_data
        business.withdraw(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        messages.success(self.request, f"{data['amount']} withdrawn from {business.name} into "
                                       f"{data['savings_account']}. Capital is now {business.capital()}.")
        return super().form_valid(form)


class BusinessInjectView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    """Put more capital into an active business from savings."""
    template_name = 'networth/business_form.html'
    form_class = BusinessInjectForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Add Capital'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.kwargs['pk']})

    def form_valid(self, form):
        business = self.get_business()
        data = form.cleaned_data
        business.inject(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        messages.success(self.request, f"{data['amount']} added to {business.name} from "
                                       f"{data['savings_account']}. Capital is now {business.capital()}.")
        return super().form_valid(form)


class BusinessRevalueView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    """Record a gain or loss in a business's value without moving any cash."""
    template_name = 'networth/business_form.html'
    form_class = BusinessRevalueForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Revalue Business'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.kwargs['pk']})

    def form_valid(self, form):
        business = self.get_business()
        data = form.cleaned_data
        change = business.revalue(data['new_value'], data['timestamp'], data['reason'])
        direction = 'up' if change.amount > 0 else 'down'
        messages.success(self.request, f'{business.name} revalued {direction} by {abs(change)} '
                                       f'to {business.capital()}.')
        return super().form_valid(form)


class BusinessPlowBackView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    """Close the financial year by keeping its profit in the business."""
    template_name = 'networth/business_form.html'
    form_class = BusinessPlowBackForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Plow Back Profit'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.kwargs['pk']})

    def form_valid(self, form):
        business = self.get_business()
        profit = form.cleaned_data['profit']
        next_start = business.plow_back(profit, form.cleaned_data['timestamp'])
        messages.success(self.request, f'{profit} plowed back into {business.name}. Capital is now '
                                       f'{business.capital()}, and its next year starts {next_start}.')
        return super().form_valid(form)


class BusinessDistributeView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    """Pay profit out of the business into savings without touching its capital."""
    template_name = 'networth/business_form.html'
    form_class = BusinessDistributeForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Distribute Profit'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.kwargs['pk']})

    def form_valid(self, form):
        business = self.get_business()
        data = form.cleaned_data
        business.distribute(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        messages.success(self.request, f"{data['amount']} of profit from {business.name} paid into "
                                       f"{data['savings_account']}.")
        return super().form_valid(form)


class BusinessReverseView(LoginRequiredMixin, OpenBusinessMixin, FormView):
    """Undo the business's latest entry with an equal and opposite one."""
    template_name = 'networth/business_form.html'
    form_class = BusinessReverseForm

    def get(self, request, *args, **kwargs):
        return self.refuse_if_not_latest() or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self.refuse_if_not_latest() or super().post(request, *args, **kwargs)

    def refuse_if_not_latest(self):
        refused = self.refuse_if_closed()
        if refused:
            return refused
        business = self.get_business()
        self.entry = business.reversible_entry()
        if self.entry is None or self.entry.pk != self.kwargs['entry_pk']:
            messages.error(self.request, 'Only the latest entry can be reversed, and not funding or liquidation.')
            return redirect('networth-business-detail', pk=business.pk)
        return None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['entry'] = self.entry
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        entry = self.entry
        context['title'] = f'Reverse: {entry.get_kind_display()} of {entry.amount}'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.kwargs['pk']})

    def form_valid(self, form):
        business = self.get_business()
        data = form.cleaned_data
        try:
            business.reverse_entry(self.entry, data['timestamp'], data['reason'], data.get('savings_account'))
        except ValueError as error:          # e.g. the savings account can't cover it any more
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, f'{self.entry.get_kind_display()} of {self.entry.amount} reversed. '
                                       f'Capital is now {business.capital()}.')
        return super().form_valid(form)


class BusinessReCapitalizeView(LoginRequiredMixin, OwnedBusinessMixin, FormView):
    """Start the next financial year of a liquidated business, funded from savings."""
    template_name = 'networth/business_form.html'
    form_class = ReCapitalizeForm

    def get(self, request, *args, **kwargs):
        return self.refuse_if_not_ready() or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self.refuse_if_not_ready() or super().post(request, *args, **kwargs)

    def refuse_if_not_ready(self):
        business = self.get_business()
        refusal = business.recapitalize_refusal()
        if refusal:
            messages.error(self.request, refusal)
            return redirect('networth-business-detail', pk=business.pk)
        return None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Re-capitalize for the Next Year'
        context['business'] = self.get_business()
        return context

    def get_success_url(self):
        return reverse('networth-business-detail', kwargs={'pk': self.new_business.pk})

    def form_valid(self, form):
        business = self.get_business()
        data = form.cleaned_data
        self.new_business = business.re_capitalize(data['savings'], data['capital'], data['date'])
        messages.success(self.request, f"{business.name} re-capitalized with {data['capital']} "
                                       f"for the year starting {data['date']}.")
        return super().form_valid(form)
