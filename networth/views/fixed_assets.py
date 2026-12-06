from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView, DetailView, UpdateView, FormView

from ..forms import (FixedAssetCreateForm, FixedAssetUpdateForm, FixedAssetImproveForm, FixedAssetExpenseForm,
                     FixedAssetRevalueForm, FixedAssetSellForm, FixedAssetTenancyForm,
                     FixedAssetTenancyUpdateForm, FixedAssetCollectRentForm, FixedAssetReverseForm)
from ..locations import LocationChoicesMixin
from djmoney.money import Money

from ..models import Saving, FixedAsset
from ..tools import get_value


def detail_url(pk):
    return reverse('networth-fixed-asset-detail', kwargs={'pk': pk})


class OwnedFixedAssetMixin:
    """For views on one asset (`pk` in the URL): only the owner's asset is found; anyone
    else gets a 404."""

    def get_asset(self):
        if not hasattr(self, '_asset'):
            self._asset = get_object_or_404(FixedAsset.objects.select_related('rent'),
                                            pk=self.kwargs['pk'], owner=self.request.user)
        return self._asset


class FixedAssetActionView(LoginRequiredMixin, OwnedFixedAssetMixin, FormView):
    """A form that changes an asset the user still owns. Subclasses set `title` and
    `perform(asset, data)`, which returns the success message or raises ValueError."""
    template_name = 'networth/fixed_asset_form.html'
    title = ''
    needs_tenancy = False

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            refusal = self.refusal(self.get_asset())
            if refusal:
                messages.error(request, refusal)
                return redirect(detail_url(self.kwargs['pk']))
        return super().dispatch(request, *args, **kwargs)

    def refusal(self, asset):
        if not asset.is_active:
            return f'{asset.name} has been sold.'
        if self.needs_tenancy and (asset.rent is None or not asset.rent.is_active):
            return f'{asset.name} has no active tenancy.'
        return None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(asset=self.get_asset(), user=self.request.user)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, asset=self.get_asset())
        return context

    def get_success_url(self):
        return detail_url(self.kwargs['pk'])

    def form_valid(self, form):
        try:
            message = self.perform(self.get_asset(), form.cleaned_data)
        except ValueError as error:     # e.g. the account can't cover it any more
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, message)
        return super().form_valid(form)


class FixedAssetListView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'networth/fixed_asset_list.html'

    def test_func(self):
        return self.request.user.is_staff

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        owned = FixedAsset.objects.filter(owner=self.request.user)
        active = owned.filter(is_active=True).select_related('rent').order_by('value_currency', 'name')
        year = timezone.localdate().year

        context['assets'] = active
        context['totals'] = get_value(active.order_by(), 'asset')   # ordering by name would defeat DISTINCT
        context['to_usd_total'] = sum((fa.to_usd() for fa in active), Money(0, 'USD'))
        context['rent_due'] = [fa for fa in active if fa.rent and (fa.rent.is_overdue() or fa.rent.is_due_soon())]
        context['let_count'] = sum(1 for fa in active if fa.rent and fa.rent.is_active)
        context['year'] = str(year)
        context['income'] = [(fa, fa.income(year)) for fa in active if fa.rent_id]
        context['sold'] = owned.filter(is_active=False).order_by('-date')
        return context


class FixedAssetCreateView(LocationChoicesMixin, LoginRequiredMixin, FormView):
    """Add a fixed asset. Reached from the list, or from a savings account (`pk`), which
    is then the account it is paid from."""
    form_class = FixedAssetCreateForm
    template_name = 'networth/fixed_asset_form.html'

    def get_savings_account(self):
        pk = self.kwargs.get('pk')
        return get_object_or_404(Saving, pk=pk, owner=self.request.user) if pk else None

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=self.request.user, savings_account=self.get_savings_account())
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['title'] = 'Add a Fixed Asset'
        return context

    def get_success_url(self):
        return detail_url(self.asset.pk)

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            self.asset = FixedAsset.acquire(
                owner=self.request.user, name=data['name'], value=data['value'], date=data['date'],
                host_country=data['host_country'], description=data['description'],
                growth_rate=data['growth_rate'], savings_account=data['savings_account'])
        except ValueError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        source = f"paid from {data['savings_account'].holder}" if data['savings_account'] else 'recorded as owned'
        messages.success(self.request, f'{self.asset.name} added at {self.asset.value}, {source}.')
        return super().form_valid(form)


class FixedAssetDetailView(LoginRequiredMixin, DetailView):
    model = FixedAsset
    template_name = 'networth/fixed_asset_detail.html'

    def get_queryset(self):
        return FixedAsset.objects.filter(owner=self.request.user).select_related('rent')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        asset = self.object
        year = timezone.localdate().year
        cost = asset.cost()
        context.update(
            ledger=asset.ledger(),
            reversible=asset.reversible_entry(),
            cost=cost,
            gain=asset.value - cost,
            year=str(year),
            income_year=asset.income(year),
            income_all=asset.income(),
            gross_yield=asset.gross_yield(),
            sale=asset.sale_entry(),
        )
        if context['sale']:
            context['sale_gain'] = context['sale'].amount - asset.value
        return context


class FixedAssetUpdateView(LocationChoicesMixin, LoginRequiredMixin, UpdateView):
    model = FixedAsset
    template_name = 'networth/fixed_asset_form.html'
    form_class = FixedAssetUpdateForm

    def get_queryset(self):
        return FixedAsset.objects.filter(owner=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title='Edit Details', asset=self.object)
        return context

    def get_success_url(self):
        return detail_url(self.object.pk)

    def form_valid(self, form):
        messages.success(self.request, f'{form.instance.name} updated.')
        return super().form_valid(form)


class FixedAssetRevalueView(FixedAssetActionView):
    form_class = FixedAssetRevalueForm
    title = 'Revalue'

    def perform(self, asset, data):
        change = asset.revalue(data['new_value'], data['timestamp'], data['reason'])
        return f"{asset.name} revalued {'up' if change.amount > 0 else 'down'} by {abs(change)} to {asset.value}."


class FixedAssetImproveView(FixedAssetActionView):
    form_class = FixedAssetImproveForm
    title = 'Record an Improvement'

    def perform(self, asset, data):
        asset.improve(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        return f"{data['amount']} spent on {asset.name} from {data['savings_account'].holder}. Value is now {asset.value}."


class FixedAssetExpenseView(FixedAssetActionView):
    form_class = FixedAssetExpenseForm
    title = 'Record an Expense'

    def perform(self, asset, data):
        asset.add_expense(data['amount'], data['savings_account'], data['timestamp'], data['description'])
        return f"Expense of {data['amount']} on {asset.name} paid from {data['savings_account'].holder}."


class FixedAssetSellView(FixedAssetActionView):
    form_class = FixedAssetSellForm
    title = 'Sell or Dispose'

    def perform(self, asset, data):
        gain = asset.sell(data['price'], data['savings_account'], data['timestamp'], data['description'])
        outcome = f"a gain of {gain}" if gain.amount > 0 else f"a loss of {-gain}" if gain.amount < 0 else 'no gain or loss'
        return f"{asset.name} sold for {data['price']}, {outcome} on its value."


class FixedAssetRentView(FixedAssetActionView):
    """Start a tenancy (also after an earlier one has ended)."""
    form_class = FixedAssetTenancyForm
    title = 'Let Out'

    def refusal(self, asset):
        refusal = super().refusal(asset)
        if not refusal and asset.rent is not None and asset.rent.is_active:
            refusal = f'{asset.name} is already let. End the tenancy before starting a new one.'
        return refusal

    def perform(self, asset, data):
        rent = asset.start_tenancy(data['amount'], data['date'], data['duration'], data['period'],
                                   data['savings_account'])
        return f'{asset.name} let from {rent.date}. Next rent is due {rent.due_date()}.'


class FixedAssetUpdateRentView(FixedAssetActionView):
    """Change the current tenancy's terms. The URL's `rent_pk` must be that tenancy."""
    form_class = FixedAssetTenancyUpdateForm
    title = 'Edit Tenancy'
    needs_tenancy = True

    def refusal(self, asset):
        refusal = super().refusal(asset)
        if not refusal and asset.rent_id != self.kwargs['rent_pk']:
            refusal = 'Only the current tenancy can be edited.'
        return refusal

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['instance'] = self.get_asset().rent
        return kwargs

    def form_valid(self, form):
        form.save()
        messages.success(self.request, f'Tenancy updated. Next rent is due {form.instance.due_date()}.')
        return redirect(self.get_success_url())


class FixedAssetCollectRentView(FixedAssetActionView):
    form_class = FixedAssetCollectRentForm
    title = 'Collect Rent'
    needs_tenancy = True

    def perform(self, asset, data):
        entry = asset.collect_rent(data['savings_account'], data['timestamp'], data['amount'])
        return (f"{data['amount']} received into {data['savings_account'].holder} ({entry.description.lower()}). "
                f"Next rent is due {asset.rent.due_date()}.")


class FixedAssetReverseView(FixedAssetActionView):
    """Undo the asset's latest entry with an equal and opposite one."""
    form_class = FixedAssetReverseForm

    def refusal(self, asset):
        refusal = super().refusal(asset)
        if refusal:
            return refusal
        self.entry = asset.reversible_entry()
        if self.entry is None or self.entry.pk != self.kwargs['entry_pk']:
            return 'Only the latest entry can be reversed, and not the purchase or sale.'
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

    def perform(self, asset, data):
        asset.reverse_entry(self.entry, data['timestamp'], data['reason'])
        return f'{self.entry.get_kind_display()} of {self.entry.amount} reversed.'


class FixedAssetTenancyActionView(LoginRequiredMixin, OwnedFixedAssetMixin, View):
    """POST-only: end or resume the tenancy."""
    http_method_names = ['post']
    action = ''

    def post(self, request, *args, **kwargs):
        asset = self.get_asset()
        try:
            if self.action == 'end':
                asset.end_tenancy()
                messages.success(request, f'Tenancy of {asset.name} ended.')
            else:
                asset.resume_tenancy()
                messages.success(request, f'Tenancy of {asset.name} resumed. Next rent is due {asset.rent.due_date()}.')
        except ValueError as error:
            messages.error(request, str(error))
        return redirect(detail_url(asset.pk))


class FixedAssetStopRentView(FixedAssetTenancyActionView):
    action = 'end'


class FixedAssetRestoreRentView(FixedAssetTenancyActionView):
    action = 'resume'
