import datetime

from django.db import transaction as db_transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.contrib import messages
from django.views.generic import ListView, FormView
from django.contrib.auth.mixins import LoginRequiredMixin

from djmoney.models.fields import Money

from ..forms import RewardFundForm, InjectFundForm
from ..models import Saving, RewardFund, FinancialData
from ..tools import exchange_rate


class RewardFundListView(LoginRequiredMixin, ListView):
    model = RewardFund
    template_name = 'networth/reward_list.html'
    context_object_name = 'rewards'

    def get_queryset(self):
        return RewardFund.objects.filter(owner=self.request.user).order_by('-date')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rewards = context['rewards']

        def _to_usd_amount(reward):
            if reward.amount.currency != 'USD':
                return reward.amount.amount / exchange_rate(reward.amount.currency)[0].amount
            return reward.amount.amount

        context['to_usd_total'] = Money(sum(_to_usd_amount(r) for r in rewards), 'USD')

        current_year = datetime.date.today().year
        ytd_rewards = rewards.filter(date__year=current_year)
        context['ytd_usd_total'] = Money(sum(_to_usd_amount(r) for r in ytd_rewards), 'USD')

        fd_this_year = FinancialData.objects.filter(
            owner=self.request.user, date__year=current_year
        ).order_by('date')
        growth_usd = 0
        if fd_this_year.exists():
            growth = fd_this_year.last().worth - fd_this_year.first().worth
            if growth.currency != 'USD':
                growth_usd = growth.amount / exchange_rate(growth.currency)[0].amount
            else:
                growth_usd = growth.amount
        context['networth_growth_usd'] = Money(growth_usd, 'USD')
        context['reward_growth_chart'] = {
            'labels': ['Reward Taken', 'Networth Growth'],
            'values': [float(context['ytd_usd_total'].amount), float(max(growth_usd, 0))],
        }
        return context


class ExternalFundHome(LoginRequiredMixin, ListView):
    model = Saving
    template_name = 'networth/external_fund.html'

    def get_queryset(self):
        return Saving.objects.filter(owner=self.request.user).order_by('value_currency', 'holder')

    def post(self, request, *args, **kwargs):
        if not ('radioAction' in request.POST and 'radioSaving' in request.POST):
            messages.info(request, "You must choose Action to take and Saving Account to proceed")
            return super().get(request, *args, **kwargs)

        if request.POST['radioAction'] == 'borrow':
            reverse_url = reverse('networth-borrow-fund', kwargs={'pk': request.POST['radioSaving']})
        elif request.POST['radioAction'] == 'reward':
            reverse_url = reverse("networth-reward-fund", kwargs={'pk': request.POST['radioSaving']})
        else:
            reverse_url = reverse("networth-inject-fund", kwargs={'pk': request.POST['radioSaving']})
        return redirect(reverse_url)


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

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(title=self.title, explanation=self.explanation, account=self.get_account())
        return context

    def get_success_url(self):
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
