import datetime
from decimal import Decimal, ROUND_DOWN
from django import forms
from django.forms import ValidationError
from django.utils import timezone
from django.utils.safestring import mark_safe
from .models import (Investment, Stock, Saving, Business, BusinessTransaction, FixedAsset, RewardFund, BorrowedFund,
                     InjectFund, Rent, InfoNote)
from account.models import User
from account.models import Preference
from djmoney.forms.fields import MoneyField, Money
from django.core.validators import MaxValueValidator

class OptionChoices:

    @classmethod
    def get_options(cls):
        return {
            'categories': [('GIC', 'GIC'), ('FD', 'Fixed Deposit'), ('TB', 'Treasury Bills'), ('CP', 'Commercial Paper')],
            'stock_type': [('Scotia', 'Scotia')]
        }
    
    PAYMENT_PERIOD = [('monthly', 'Monthly'), ('bi-weekly', 'Bi-weekly'), ('yearly', 'Yearly'), ('daily', 'Daily'), ('one-time', 'One-time')]

class DatalistWidget(forms.TextInput):
    def __init__(self, choices=(), attrs=None):
        self.choices = list(choices)
        super().__init__(attrs)

    def render(self, name, value, attrs=None, renderer=None):
        list_id = f'datalist_{name}'
        attrs = dict(attrs or {}, list=list_id)
        input_html = super().render(name, value, attrs, renderer)
        options = ''.join(f'<option value="{c[0]}">' for c in self.choices if c[0])
        return mark_safe(f'{input_html}<datalist id="{list_id}">{options}</datalist>')


def date_time_field(label='Date'):
    return forms.DateTimeField(label=label, initial=timezone.now,
                               widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}))


SAVINGS_CATEGORIES = ('Chequing', 'Savings', 'TFSA', 'RRSP', 'FHSA', 'Domiciliary', 'Fixed Deposit')


def savings_suggestions(user):
    """Datalist widgets suggesting the user's existing account holders and types."""
    accounts = Saving.objects.filter(owner=user)
    holders = set(accounts.values_list('holder', flat=True))
    preference = Preference.objects.filter(user=user).first()
    if preference and preference.savings_holders:
        holders |= set(preference.savings_holders)
    categories = set(accounts.values_list('category', flat=True)) | set(SAVINGS_CATEGORIES)
    return (DatalistWidget(choices=[(h, h) for h in sorted(holders) if h]),
            DatalistWidget(choices=[(c, c) for c in sorted(categories) if c]))


class SavingForm(forms.ModelForm):
    """Open a savings account with the balance it holds today."""
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), initial=datetime.date.today,
                           label='Opened')

    class Meta:
        model = Saving
        fields = ['holder', 'category', 'value', 'date', 'host_country', 'description']
        labels = {'holder': 'Bank or institution', 'category': 'Account type', 'value': 'Current balance'}
        help_texts = {'value': 'Its currency is the account\'s currency for good.',
                      'category': 'E.g. Chequing, TFSA. Choose one or type your own.'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.fields['holder'].widget, self.fields['category'].widget = savings_suggestions(self.user)
        self.fields['description'].required = False

    def clean_value(self):
        value = self.cleaned_data['value']
        if value.amount < 0:
            raise ValidationError('A balance cannot be negative.')
        return value


class SavingFormUpdate(forms.ModelForm):
    """Edit an account's details. The balance only changes through money moving in or out."""
    date = forms.DateField(widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}), label='Opened')

    class Meta:
        model = Saving
        fields = ['holder', 'category', 'date', 'host_country', 'description']
        labels = {'holder': 'Bank or institution', 'category': 'Account type'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.fields['holder'].widget, self.fields['category'].widget = savings_suggestions(self.user)
        self.fields['description'].required = False


class AccountChoiceField(forms.ModelChoiceField):
    """A savings account, shown by holder, type and balance."""

    def label_from_instance(self, obj):
        return f'{obj.holder} · {obj.category} ({obj.value})'


class ConversionForm(forms.Form):
    """Change money from one account into another account's currency."""
    source_account = AccountChoiceField(queryset=Saving.objects.none(), label='From')
    receiver_account = AccountChoiceField(queryset=Saving.objects.none(), label='To')
    amount = MoneyField(decimal_places=2, help_text='In either account\'s currency: what leaves the first '
                                                    'account, or what arrives in the second.')
    exchange_rate = MoneyField(decimal_places=2, min_value=Decimal('0.01'),
                               help_text='How much of one currency one unit of the other buys, '
                                         'e.g. NGN 1,150 for one CAD.')
    timestamp = date_time_field()

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user')
        source = kwargs.pop('source', None)
        super().__init__(*args, **kwargs)
        queryset = Saving.objects.filter(owner=user).order_by('value_currency', 'holder')
        self.fields['source_account'].queryset = queryset
        self.fields['receiver_account'].queryset = queryset
        if source is not None:
            self.initial.setdefault('source_account', source.pk)
            self.initial.setdefault('amount', [None, str(source.value.currency)])

    def clean(self):
        cleaned_data = super().clean()
        source, receiver = cleaned_data.get('source_account'), cleaned_data.get('receiver_account')
        amount, rate = cleaned_data.get('amount'), cleaned_data.get('exchange_rate')
        if None in (source, receiver, amount, rate):
            return cleaned_data       # the field errors already say what is missing

        source_currency, receiver_currency = source.value.currency, receiver.value.currency
        if source == receiver or source_currency == receiver_currency:
            self.add_error('receiver_account', f'Choose an account in another currency than {source_currency}. '
                                               f'To move money in the same currency, use Transfer.')
            return cleaned_data
        currencies = (source_currency, receiver_currency)
        if amount.currency not in currencies:
            self.add_error('amount', f'Enter it in {source_currency} or {receiver_currency}.')
            return cleaned_data
        if rate.currency not in currencies:
            self.add_error('exchange_rate', f'Enter it in {source_currency} or {receiver_currency}.')
            return cleaned_data

        # How much receiver currency one unit of source currency buys
        per_source = rate.amount if rate.currency == receiver_currency else 1 / rate.amount
        if amount.currency == source_currency:
            converted = Money(round(amount.amount * per_source, 2), receiver_currency)
        else:
            converted = amount
            amount = Money(round(amount.amount / per_source, 2), source_currency)

        if amount > source.value:
            self.add_error('amount', f'Insufficient funds: {source.holder} has {source.value} '
                                     f'and this needs {amount}.')
        cleaned_data['amount'], cleaned_data['converted_amount'] = amount, converted
        return cleaned_data


INVESTMENT_CATEGORIES = [('GIC', 'GIC'), ('FD', 'Fixed Deposit'), ('TB', 'Treasury Bills'), ('CP', 'Commercial Paper')]


def investment_widgets(user, current_category=None):
    """Holder suggestions from the user's investments, and category choices that keep any
    category already in use."""
    investments = Investment.objects.filter(owner=user)
    holders = set(investments.values_list('holder', flat=True))
    preference = Preference.objects.filter(user=user).first()
    if preference and preference.investment_holders:
        holders |= set(preference.investment_holders)
    known = {code for code, _ in INVESTMENT_CATEGORIES}
    extra = (set(investments.values_list('category', flat=True)) | {current_category}) - known - {None, ''}
    choices = INVESTMENT_CATEGORIES + [(c, c) for c in sorted(extra)]
    return DatalistWidget(choices=[(h, h) for h in sorted(holders) if h]), choices


class InvestmentCreateForm(forms.ModelForm):
    """Put money from savings into a fixed-term investment."""
    savings_account = AccountChoiceField(queryset=Saving.objects.none(), label='Paid from')
    start_date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), initial=datetime.date.today)
    category = forms.ChoiceField(choices=())

    class Meta:
        model = Investment
        fields = ['holder', 'category', 'savings_account', 'principal', 'rate', 'start_date', 'duration',
                  'host_country', 'description']
        labels = {'holder': 'Bank or institution', 'rate': 'Rate (% a year)', 'duration': 'Term (days)'}
        help_texts = {'duration': 'E.g. 365 for a year, 91 for three months.'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        savings_account = kwargs.pop('savings_account', None)
        super().__init__(*args, **kwargs)
        self.fields['savings_account'].queryset = Saving.objects.filter(owner=self.user).order_by('value_currency', 'holder')
        self.fields['holder'].widget, self.fields['category'].choices = investment_widgets(self.user)
        self.fields['description'].required = False
        if savings_account is not None:
            # The view swaps in its own location field, so preset through `initial`
            self.initial.setdefault('savings_account', savings_account.pk)
            self.initial.setdefault('principal', [None, str(savings_account.value.currency)])
            self.initial.setdefault('host_country', savings_account.host_country)

    def clean(self):
        cleaned_data = super().clean()
        principal, savings = cleaned_data.get('principal'), cleaned_data.get('savings_account')
        rate, duration = cleaned_data.get('rate'), cleaned_data.get('duration')
        if rate is not None and rate < 0:
            self.add_error('rate', 'A rate cannot be negative.')
        if duration is not None and duration <= 0:
            self.add_error('duration', 'Enter a term of at least one day.')
        if principal is None or savings is None:
            return cleaned_data
        if principal.amount <= 0:
            self.add_error('principal', 'Enter a principal above zero.')
        elif principal.currency != savings.value.currency:
            self.add_error('savings_account', f'Choose an account in {principal.currency}.')
        elif principal > savings.value:
            self.add_error('savings_account', f'Insufficient funds: {savings.holder} has {savings.value}.')
        return cleaned_data


class InvestmentUpdateForm(forms.ModelForm):
    """Correct an investment's details. The principal only changes by rolling over."""
    start_date = forms.DateField(widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    category = forms.ChoiceField(choices=())

    class Meta:
        model = Investment
        fields = ['holder', 'category', 'rate', 'start_date', 'duration', 'host_country', 'description']
        labels = {'holder': 'Bank or institution', 'rate': 'Rate (% a year)', 'duration': 'Term (days)'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.fields['holder'].widget, self.fields['category'].choices = investment_widgets(
            self.user, self.instance.category)
        self.fields['description'].required = False


class InvestmentFormMixin:
    """Forms for one investment: savings accounts are the owner's, in its currency."""

    def __init__(self, *args, **kwargs):
        self.investment = kwargs.pop('investment')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.currency = self.investment.principal.currency
        self.accounts = Saving.objects.filter(owner=user, value_currency=self.currency).order_by('holder')
        self.fields['savings_account'].queryset = self.accounts
        self.fields['savings_account'].initial = self.accounts.first()

    def money(self, name):
        value = self.cleaned_data[name]
        if value < 0:
            raise ValidationError('Cannot be negative.')
        return Money(value, self.currency)


class InvestmentTerminationForm(InvestmentFormMixin, forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, label='Amount received')
    savings_account = AccountChoiceField(queryset=Saving.objects.none(), label='Paid into')
    timestamp = date_time_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        inv = self.investment
        expected = inv.principal + inv.present_roi()
        self.fields['amount'].initial = round(expected.amount, 2)
        self.fields['amount'].help_text = (
            f'Principal {inv.principal} plus interest so far {inv.present_roi()}. '
            f'Change it to what was actually paid, e.g. after a penalty for closing early.')

    def clean_amount(self):
        return self.money('amount')


class InvestmentRolloverForm(InvestmentFormMixin, forms.Form):
    interest = forms.DecimalField(max_digits=12, decimal_places=2, label='Interest earned this term')
    option = forms.ChoiceField(widget=forms.RadioSelect, initial='PI', label='The interest', choices=[
        ('PI', 'Reinvest it with the principal'), ('PO', 'Pay it into savings')])
    savings_account = AccountChoiceField(queryset=Saving.objects.none(), label='Paid into', required=False,
                                         help_text='Only used when the interest is paid into savings.')
    start_date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), label='New term starts')
    rate = forms.FloatField(label='New rate (% a year)', min_value=0)
    duration = forms.IntegerField(label='New term (days)', min_value=1, max_value=32767,
                                  validators=[MaxValueValidator(32767)])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        inv = self.investment
        self.fields['interest'].initial = round(inv.present_roi().amount, 2)
        self.fields['interest'].help_text = (f'Worked out as {inv.present_roi()} at {inv.rate}%. '
                                             f'Change it to what the bank actually paid.')
        self.fields['start_date'].initial = inv.maturity()     # a bank rolls a term over on maturity
        self.fields['rate'].initial = inv.rate
        self.fields['duration'].initial = inv.duration

    def clean_interest(self):
        return self.money('interest')

    def clean_start_date(self):
        start = self.cleaned_data['start_date']
        if start <= self.investment.start_date:
            raise ValidationError(f'The new term must start after {self.investment.start_date}.')
        return start

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('option') == 'PO' and not cleaned_data.get('savings_account'):
            self.add_error('savings_account', 'Choose the account the interest is paid into.')
        return cleaned_data


class BusinessCreateForm(forms.ModelForm):
    """Start a business funded from one of the user's savings accounts."""
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), initial=datetime.date.today,
                           label='Start date', help_text='Its financial year runs a year from this date.')
    savings_account = forms.ModelChoiceField(queryset=Saving.objects.none(), label='Funded from')

    class Meta:
        model = Business
        fields = ['name', 'date', 'savings_account', 'shares', 'unit_cost', 'host_country']
        labels = {'unit_cost': 'Unit cost'}
        help_texts = {'shares': 'Capital is shares × unit cost. Later capital moves in whole shares.'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        savings_account = kwargs.pop('savings_account', None)
        super().__init__(*args, **kwargs)
        self.fields['savings_account'].queryset = Saving.objects.filter(owner=self.user)
        self.fields['savings_account'].label_from_instance = lambda s: f'{s.holder} ({s.value})'
        names = sorted(set(Business.objects.filter(owner=self.user).values_list('name', flat=True)))
        self.fields['name'].widget = DatalistWidget(choices=[(n, n) for n in names])
        if savings_account is not None:
            # The view swaps in its own location field, so preset through `initial`
            self.initial.setdefault('savings_account', savings_account.pk)
            self.initial.setdefault('unit_cost', [None, str(savings_account.value.currency)])
            self.initial.setdefault('host_country', savings_account.host_country)

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        clash = Business.objects.filter(owner=self.user, is_active=True, name__iexact=name)
        if clash.exists():
            raise ValidationError(f'You already have an active business called {clash.first().name}.')
        return name

    def clean(self):
        cleaned_data = super().clean()
        unit_cost, shares = cleaned_data.get('unit_cost'), cleaned_data.get('shares')
        savings = cleaned_data.get('savings_account')
        if unit_cost is None or shares is None or savings is None:
            return cleaned_data   # the field errors already explain what's wrong

        if unit_cost.amount <= 0 or shares <= 0:
            raise ValidationError('Enter shares and a unit cost above zero.')
        if savings.value.currency != unit_cost.currency:
            self.add_error('savings_account', f'Choose an account in {unit_cost.currency}.')
        elif savings.value < unit_cost * shares:
            self.add_error('savings_account', f'Insufficient funds: the capital is {unit_cost * shares} '
                                              f'and {savings.holder} has {savings.value}.')
        return cleaned_data

class SavingsAccountField(forms.ModelChoiceField):
    """A savings account, shown by holder and balance."""

    def label_from_instance(self, obj):
        return f'{obj.holder} ({obj.value})'


class FixedAssetCreateForm(forms.ModelForm):
    """Add a fixed asset: bought from savings, or one already owned."""
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), initial=datetime.date.today,
                           label='Date acquired')
    savings_account = SavingsAccountField(
        queryset=Saving.objects.none(), required=False, label='Paid from',
        empty_label='Not paid from savings (already owned)',
        help_text='The price comes out of this account. Leave empty for an asset you already own.')

    class Meta:
        model = FixedAsset
        fields = ['name', 'value', 'date', 'savings_account', 'host_country', 'growth_rate', 'description']
        labels = {'value': 'Price / value', 'growth_rate': 'Expected growth (% a year)'}
        help_texts = {'growth_rate': 'Used only for forecasts.'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        savings_account = kwargs.pop('savings_account', None)
        super().__init__(*args, **kwargs)
        self.fields['savings_account'].queryset = Saving.objects.filter(owner=self.user)
        if savings_account is not None:
            # The view swaps in its own location field, so preset through `initial`
            self.initial.setdefault('savings_account', savings_account.pk)
            self.initial.setdefault('value', [None, str(savings_account.value.currency)])
            self.initial.setdefault('host_country', savings_account.host_country)

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        clash = FixedAsset.objects.filter(owner=self.user, is_active=True, name__iexact=name)
        if clash.exists():
            raise ValidationError(f'You already have a fixed asset called {clash.first().name}.')
        return name

    def clean(self):
        cleaned_data = super().clean()
        value, savings = cleaned_data.get('value'), cleaned_data.get('savings_account')
        if value is None:
            return cleaned_data
        if value.amount <= 0:
            self.add_error('value', 'Enter a value above zero.')
        elif savings is not None:
            if savings.value.currency != value.currency:
                self.add_error('savings_account', f'Choose an account in {value.currency}.')
            elif savings.value < value:
                self.add_error('savings_account', f'Insufficient funds: {savings.holder} has {savings.value}.')
        return cleaned_data


class FixedAssetUpdateForm(forms.ModelForm):
    """Edit the details. Value changes go through revalue, improve or sell so the ledger
    keeps track of them."""

    class Meta:
        model = FixedAsset
        fields = ['name', 'host_country', 'growth_rate', 'description']
        labels = {'growth_rate': 'Expected growth (% a year)'}


class FixedAssetFormMixin:
    """Forms for one asset: amounts are in the asset's currency, and cash moves through
    the owner's savings accounts in that currency."""
    paying_out = False      # whether the savings account pays (needs the funds)

    def __init__(self, *args, **kwargs):
        self.asset = kwargs.pop('asset')
        self.user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.currency = self.asset.value.currency
        if 'savings_account' in self.fields:
            qs = Saving.objects.filter(owner=self.user, value_currency=self.currency)
            self.fields['savings_account'].queryset = qs
            if self.fields['savings_account'].required:
                self.fields['savings_account'].initial = qs.first()

    def money(self, name):
        value = self.cleaned_data.get(name)
        return None if value is None else Money(value, self.currency)

    def clean(self):
        cleaned_data = super().clean()
        amount, savings = cleaned_data.get('amount'), cleaned_data.get('savings_account')
        if self.paying_out and amount is not None and savings is not None and savings.value < amount:
            self.add_error('amount', f'Insufficient funds: {savings.holder} has {savings.value}.')
        return cleaned_data


def amount_field(label='Amount', **kwargs):
    return forms.DecimalField(label=label, max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                              widget=forms.NumberInput(), **kwargs)


class FixedAssetImproveForm(FixedAssetFormMixin, forms.Form):
    paying_out = True
    amount = amount_field(help_text='Adds to the value, e.g. an extension or a new roof. '
                                    'For repairs and running costs use Expense.')
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid from')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)

    def clean_amount(self):
        return self.money('amount')


class FixedAssetExpenseForm(FixedAssetFormMixin, forms.Form):
    paying_out = True
    amount = amount_field(help_text='Repairs, tax, insurance, agent fees: comes off the income, '
                                    'the value is unchanged.')
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid from')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200)

    def clean_amount(self):
        return self.money('amount')


class FixedAssetRevalueForm(FixedAssetFormMixin, forms.Form):
    new_value = amount_field(label='New value')
    timestamp = date_time_field()
    reason = forms.CharField(max_length=200, help_text='E.g. professional valuation, market estimate.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_value'].help_text = f'In {self.currency}. It is now {self.asset.value}.'

    def clean_new_value(self):
        value = self.money('new_value')
        if value == self.asset.value:
            raise ValidationError(f'That is the current value ({value}).')
        return value


class FixedAssetSellForm(FixedAssetFormMixin, forms.Form):
    price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'),
                               widget=forms.NumberInput(), label='Sale price')
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid into', required=False,
                                          help_text='Not needed when it was disposed of for nothing.')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['price'].help_text = (f'In {self.currency}. Its value is {self.asset.value}; '
                                          f'the difference is the gain or loss.')
        self.fields['savings_account'].initial = self.fields['savings_account'].queryset.first()

    def clean_price(self):
        return self.money('price')

    def clean(self):
        cleaned_data = super().clean()
        price = cleaned_data.get('price')
        if price is not None and price.amount and cleaned_data.get('savings_account') is None:
            self.add_error('savings_account', 'Choose the account the money went into.')
        return cleaned_data


class FixedAssetTenancyForm(FixedAssetFormMixin, forms.Form):
    """Let the asset out."""
    amount = amount_field(label='Rent')
    duration = forms.IntegerField(min_value=1, initial=1, label='Paid every')
    period = forms.ChoiceField(choices=Rent.PERIOD_CHOICES, initial=Rent.YEAR, label='')
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), initial=datetime.date.today,
                           label='Tenancy starts')
    savings_account = SavingsAccountField(
        queryset=Saving.objects.none(), required=False, label='First rent received into',
        empty_label='Not received yet (due on the start date)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['amount'].help_text = f'In {self.currency}, for each period.'
        previous = self.asset.rent
        if previous is not None and not self.is_bound:      # start from the last tenancy's terms
            self.initial.update(amount=previous.amount, duration=previous.duration, period=previous.period,
                                date=previous.due_date())


class FixedAssetTenancyUpdateForm(forms.ModelForm):
    """Change the terms of the current tenancy, or correct when the next rent is due."""
    paid_until = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), label='Next rent due')
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), label='Tenancy started')
    duration = forms.IntegerField(min_value=1, label='Paid every')

    class Meta:
        model = Rent
        fields = ('amount', 'duration', 'period', 'date', 'paid_until')
        labels = {'amount': 'Rent', 'period': ''}

    def __init__(self, *args, **kwargs):
        kwargs.pop('asset', None)
        kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.initial.setdefault('paid_until', self.instance.due_date())

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount <= 0:
            raise ValidationError('Enter a rent above zero.')
        return amount


class FixedAssetCollectRentForm(FixedAssetFormMixin, forms.Form):
    amount = amount_field()
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid into')
    timestamp = date_time_field('Date received')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        rent = self.asset.rent
        self.fields['amount'].initial = rent.amount
        self.fields['amount'].help_text = (f'In {self.currency}. Pays for the {rent.term()} from '
                                           f'{rent.due_date():%d %b %Y}.')

    def clean_amount(self):
        return self.money('amount')


class FixedAssetReverseForm(FixedAssetFormMixin, forms.Form):
    timestamp = date_time_field()
    reason = forms.CharField(max_length=200, help_text='Why the entry is being undone.')

    def __init__(self, *args, **kwargs):
        self.entry = kwargs.pop('entry')
        super().__init__(*args, **kwargs)

    def clean_timestamp(self):
        timestamp = self.cleaned_data['timestamp']
        if timestamp < self.entry.timestamp:
            raise ValidationError(f'The reversal cannot be dated before the entry '
                                  f'({timezone.localtime(self.entry.timestamp):%Y-%m-%d %H:%M}).')
        return timestamp


class BusinessUpdateForm(forms.ModelForm):
    """Edit a business's details. Capital (shares and unit cost) is left out on purpose:
    it only changes through actions that write to the ledger."""

    class Meta:
        model = Business
        fields = ['name', 'description', 'host_country', 'date']
        labels = {'date': 'Start date'}
        widgets = {'date': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['description'].required = False

class BusinessLiquidateForm(forms.Form):
    savings_account = forms.ModelChoiceField(queryset=Saving.objects.none(), label='Pay into')
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )
    return_type = forms.ChoiceField(choices=[('P', 'Profit'), ('L', 'Loss')], label='Result',
                                    widget=forms.RadioSelect, initial='P')
    value = forms.DecimalField(required=False, widget=forms.NumberInput(), decimal_places=2, label='Amount')

    def __init__(self, *args, **kwargs):
        # The view passes the owner's business; only the owner's accounts in its currency are offered
        self.business = kwargs.pop('business')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)

        self.currency = self.business.unit_cost.currency
        qs = Saving.objects.filter(owner=user, value_currency=self.currency)
        self.fields['savings_account'].queryset = qs
        self.fields['savings_account'].initial = qs.first()
        self.fields['value'].help_text = (
            f'Profit or loss on top of the capital ({self.business.capital()}), in {self.currency}. '
            f'Leave empty to take out the capital as it is.')
            
    def clean(self):
        cleaned_data = super().clean()
        if 'value' in self.errors:
            return cleaned_data

        value = cleaned_data.get('value')
        if value is None:
            value = Decimal('0')
        if value < 0:
            raise ValidationError('Value cannot take a negative value, choose "Loss" from Profit/Loss')

        capital = self.business.capital()
        if cleaned_data.get('return_type') == 'L' and value > capital.amount:
            raise ValidationError(f'A loss cannot be more than the capital ({capital})')

        cleaned_data['value'] = Money(value, self.currency)
        return cleaned_data

def whole_shares_error(amount, unit_cost, limit=None):
    """Business capital moves in whole shares. Returns an error suggesting the nearest
    valid amounts (below `limit`, if given) when `amount` isn't a multiple of `unit_cost`."""
    shares, remainder = divmod(amount.amount, unit_cost.amount)
    if not remainder:
        return None
    options = [unit_cost * n for n in (shares, shares + 1)]
    options = [str(m) for m in options if m.amount > 0 and (limit is None or m.amount < limit.amount)]
    message = f'Capital moves in whole shares of {unit_cost}, so the amount must be a multiple of it.'
    return message + (f" Try {' or '.join(options)}." if options else '')


def reachable_value_error(business, value, as_change=False):
    """Changing the unit cost (shares fixed) can only reach values in steps of
    shares x 0.01. Returns an error suggesting the nearest reachable values (or changes,
    relative to the current capital, when `as_change`) if `value` isn't one."""
    try:
        business.unit_cost_for(value)
        return None
    except ValueError:
        pass
    step = business.shares * Decimal('0.01')
    lower = (value.amount / business.shares).quantize(Decimal('0.01'), rounding=ROUND_DOWN) * business.shares
    base = business.capital().amount if as_change else Decimal('0')
    options = [Money(v - base, value.currency) for v in (lower, lower + step) if v - base > 0]
    message = (f'The unit cost is kept to the cent, so with {business.shares} shares the value moves in steps of '
               f'{Money(step, value.currency)}.')
    return message + (f" Try {' or '.join(str(o) for o in options)}." if options else '')


class BusinessWithdrawForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                                widget=forms.NumberInput())
    savings_account = forms.ModelChoiceField(queryset=Saving.objects.none(), label='Pay into')
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)

        unit_cost = self.business.unit_cost
        qs = Saving.objects.filter(owner=user, value_currency=unit_cost.currency)
        self.fields['savings_account'].queryset = qs
        self.fields['savings_account'].initial = qs.first()
        self.fields['amount'].help_text = (
            f'In {unit_cost.currency}, a whole multiple of the unit cost ({unit_cost}). '
            f'Capital is {self.business.capital()}.')

    def clean_amount(self):
        amount = Money(self.cleaned_data['amount'], self.business.unit_cost.currency)
        unit_cost = self.business.unit_cost
        capital = self.business.capital()

        if amount >= capital:
            raise ValidationError(
                f'That is all of the capital ({capital}). To take everything out, liquidate the business.')

        error = whole_shares_error(amount, unit_cost, limit=capital)
        if error:
            raise ValidationError(error)
        return amount


class BusinessInjectForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                                widget=forms.NumberInput())
    savings_account = forms.ModelChoiceField(queryset=Saving.objects.none(), label='Take from')
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)

        unit_cost = self.business.unit_cost
        qs = Saving.objects.filter(owner=user, value_currency=unit_cost.currency)
        self.fields['savings_account'].queryset = qs
        self.fields['savings_account'].initial = qs.first()
        self.fields['amount'].help_text = (
            f'In {unit_cost.currency}, a whole multiple of the unit cost ({unit_cost}). '
            f'Capital is {self.business.capital()}.')

    def clean(self):
        cleaned_data = super().clean()
        amount, savings = cleaned_data.get('amount'), cleaned_data.get('savings_account')
        if amount is None:
            return cleaned_data

        amount = Money(amount, self.business.unit_cost.currency)
        error = whole_shares_error(amount, self.business.unit_cost)
        if error:
            self.add_error('amount', error)
        elif savings and amount > savings.value:
            self.add_error('amount', f'Insufficient funds: {savings} has {savings.value}.')
        else:
            cleaned_data['amount'] = amount
        return cleaned_data


class BusinessRevalueForm(forms.Form):
    new_value = forms.DecimalField(max_digits=12, decimal_places=2, widget=forms.NumberInput(),
                                   label='New value')
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )
    reason = forms.CharField(max_length=200, help_text='E.g. stock write-off, independent valuation.')

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        kwargs.pop('user')
        super().__init__(*args, **kwargs)
        step = Money(self.business.shares * Decimal('0.01'), self.business.unit_cost.currency)
        self.fields['new_value'].help_text = (
            f'Total value of the business, now {self.business.capital()}. With {self.business.shares} '
            f'shares it moves in steps of {step}.')

    def clean_new_value(self):
        business = self.business
        value = Money(self.cleaned_data['new_value'], business.unit_cost.currency)
        if value.amount <= 0:
            raise ValidationError('A business worth nothing should be liquidated instead.')
        if value == business.capital():
            raise ValidationError(f'That is the current value ({value}).')
        error = reachable_value_error(business, value)
        if error:
            raise ValidationError(error)
        return value


class BusinessPlowBackForm(forms.Form):
    profit = forms.DecimalField(max_digits=12, decimal_places=2, widget=forms.NumberInput(),
                                label='Profit to keep in the business')
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        kwargs.pop('user')
        super().__init__(*args, **kwargs)
        business = self.business
        step = Money(business.shares * Decimal('0.01'), business.unit_cost.currency)
        self.fields['profit'].help_text = (
            f'Closes the year that started {business.date}; the business then starts its next year on '
            f'{business.next_year_start()}. The unit cost goes up, so with {business.shares} shares the '
            f'profit moves in steps of {step}. Pay out the rest with Distribute profit.')

    def clean_profit(self):
        business = self.business
        profit = Money(self.cleaned_data['profit'], business.unit_cost.currency)
        if profit.amount <= 0:
            raise ValidationError('Profit must be more than zero.')
        error = reachable_value_error(business, business.capital() + profit, as_change=True)
        if error:
            raise ValidationError(error)
        return profit

    def clean_timestamp(self):
        timestamp = self.cleaned_data['timestamp']
        if timestamp.date() < self.business.date:
            raise ValidationError(f'The year being closed started on {self.business.date}.')
        return timestamp


class BusinessDistributeForm(forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                                widget=forms.NumberInput())
    savings_account = forms.ModelChoiceField(queryset=Saving.objects.none(), label='Pay into')
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        currency = self.business.unit_cost.currency
        qs = Saving.objects.filter(owner=user, value_currency=currency)
        self.fields['savings_account'].queryset = qs
        self.fields['savings_account'].initial = qs.first()
        self.fields['amount'].help_text = f'Profit paid out, in {currency}. The capital stays the same.'

    def clean_amount(self):
        return Money(self.cleaned_data['amount'], self.business.unit_cost.currency)


class BusinessReverseForm(forms.Form):
    timestamp = forms.DateTimeField(
        label='Date',
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        initial=timezone.now
    )
    reason = forms.CharField(max_length=200, help_text='Why the entry is being undone.')
    savings_account = forms.ModelChoiceField(queryset=Saving.objects.none(), label='Savings account it used')

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        self.entry = kwargs.pop('entry')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)

        # Only older cash entries, made before they were linked to their savings entry,
        # need the account chosen
        if self.entry.kind in BusinessTransaction.MOVES_CASH and not self.entry.savings_entry_id:
            qs = Saving.objects.filter(owner=user, value_currency=self.entry.amount.currency)
            self.fields['savings_account'].queryset = qs
            self.fields['savings_account'].initial = qs.first()
        else:
            del self.fields['savings_account']

    def clean_timestamp(self):
        timestamp = self.cleaned_data['timestamp']
        if timestamp < self.entry.timestamp:
            raise ValidationError(f'The reversal cannot be dated before the entry '
                                  f'({timezone.localtime(self.entry.timestamp):%Y-%m-%d %H:%M}).')
        return timestamp


class ReCapitalizeForm(forms.Form):
    savings = forms.ModelChoiceField(queryset=Saving.objects.none(), label='From')
    capital = forms.DecimalField(max_digits=12, decimal_places=2, widget=forms.NumberInput(),
                                 min_value=Decimal('0.01'))
    date = forms.DateField(label='Next year starts', widget=forms.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, **kwargs):
        self.business = kwargs.pop('business')
        user = kwargs.pop('user')
        super().__init__(*args, **kwargs)

        unit_cost = self.business.unit_cost
        self.fields['savings'].queryset = Saving.objects.filter(owner=user, value_currency=unit_cost.currency)
        self.fields['capital'].help_text = f'In {unit_cost.currency}, a whole multiple of the unit cost ({unit_cost}).'
        self.fields['date'].initial = self.business.next_year_start()

    def clean(self):
        cleaned_data = super().clean()
        savings, capital, start = (cleaned_data.get(k) for k in ('savings', 'capital', 'date'))

        if start and start <= self.business.date:
            self.add_error('date', f'The next year must start after {self.business.date}.')

        if capital is not None:
            capital = Money(capital, self.business.unit_cost.currency)
            error = whole_shares_error(capital, self.business.unit_cost)
            if error:
                self.add_error('capital', error)
            elif savings and capital > savings.value:
                self.add_error('capital', f'Insufficient funds: {savings} has {savings.value}.')
            else:
                cleaned_data['capital'] = capital
        return cleaned_data


def stock_name_widgets(user):
    """Suggestions for a holding's name and type from the user's existing ones."""
    stocks = Stock.objects.filter(owner=user)
    names = sorted(set(stocks.values_list('holder', flat=True)))
    types = sorted(set(stocks.values_list('stock_type', flat=True)))
    return (DatalistWidget(choices=[(n, n) for n in names]), DatalistWidget(choices=[(t, t) for t in types]))


class StockCreateForm(forms.ModelForm):
    """Add a holding: bought from savings, or one already owned."""
    date_bought = forms.DateField(label='Date bought', initial=datetime.date.today,
                                  widget=forms.DateInput(attrs={'type': 'date'}))
    savings_account = None      # defined in __init__ (needs the user's accounts)

    class Meta:
        model = Stock
        # date_bought is a plain date here (the model's is a datetime), so it stays off the instance
        fields = ['holder', 'stock_type', 'units', 'unit_cost', 'host_country', 'description']
        labels = {'holder': 'Name', 'stock_type': 'Type', 'unit_cost': 'Price per unit'}
        help_texts = {'holder': 'The company or fund, e.g. FCMB.', 'stock_type': 'E.g. Shares, TFSA, a fund name.'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        savings_account = kwargs.pop('savings_account', None)
        super().__init__(*args, **kwargs)
        self.fields['holder'].widget, self.fields['stock_type'].widget = stock_name_widgets(self.user)
        self.fields['savings_account'] = SavingsAccountField(
            queryset=Saving.objects.filter(owner=self.user), required=False, label='Paid from',
            empty_label='Not paid from savings (already owned)',
            help_text='Units x price comes out of this account. Leave empty for a holding you already own.')
        self.order_fields(['holder', 'stock_type', 'units', 'unit_cost', 'date_bought', 'savings_account'])
        if savings_account is not None:
            # The view swaps in its own location field, so preset through `initial`
            self.initial.setdefault('savings_account', savings_account.pk)
            self.initial.setdefault('unit_cost', [None, str(savings_account.value.currency)])
            self.initial.setdefault('host_country', savings_account.host_country)

    def clean(self):
        cleaned_data = super().clean()
        price, units = cleaned_data.get('unit_cost'), cleaned_data.get('units')
        savings = cleaned_data.get('savings_account')
        if price is None or units is None:
            return cleaned_data
        if price.amount <= 0:
            self.add_error('unit_cost', 'Enter a price above zero.')
        elif units <= 0:
            self.add_error('units', 'Enter at least one unit.')
        elif savings is not None:
            if savings.value.currency != price.currency:
                self.add_error('savings_account', f'Choose an account in {price.currency}.')
            elif savings.value < price * units:
                self.add_error('savings_account', f'Insufficient funds: {price * units} needed, '
                                                  f'{savings.holder} has {savings.value}.')
        return cleaned_data


class StockUpdateForm(forms.ModelForm):
    """Edit the details. Units and prices change through buy, sell and price updates so
    the ledger keeps track of them."""

    class Meta:
        model = Stock
        fields = ['holder', 'stock_type', 'host_country', 'description']
        labels = {'holder': 'Name', 'stock_type': 'Type'}

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user')
        kwargs.pop('stock', None)
        super().__init__(*args, **kwargs)
        self.fields['holder'].widget, self.fields['stock_type'].widget = stock_name_widgets(user)


class StockFormMixin:
    """Forms for one holding: amounts are in its currency, cash moves through the owner's
    savings accounts in that currency."""

    def __init__(self, *args, **kwargs):
        self.stock = kwargs.pop('stock')
        self.user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.currency = self.stock.unit_cost.currency
        if 'savings_account' in self.fields:
            qs = Saving.objects.filter(owner=self.user, value_currency=self.currency)
            self.fields['savings_account'].queryset = qs
            self.fields['savings_account'].initial = qs.first()

    def money(self, name):
        value = self.cleaned_data.get(name)
        return None if value is None else Money(value, self.currency)


class StockBuyForm(StockFormMixin, forms.Form):
    units = forms.IntegerField(min_value=1)
    price = amount_field(label='Price per unit')
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid from')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['price'].initial = self.stock.unit_price.amount
        self.fields['price'].help_text = f'In {self.currency}. Units x price comes out of savings.'

    def clean_price(self):
        return self.money('price')

    def clean(self):
        cleaned_data = super().clean()
        units, price, savings = (cleaned_data.get(k) for k in ('units', 'price', 'savings_account'))
        if units and price and savings and savings.value < price * units:
            self.add_error('units', f'Insufficient funds: {price * units} needed, {savings.holder} has {savings.value}.')
        return cleaned_data


class StockSellForm(StockFormMixin, forms.Form):
    units = forms.IntegerField(min_value=1)
    proceeds = amount_field(label='Amount received', help_text='After fees.')
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid into')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['units'].initial = self.stock.units
        self.fields['units'].help_text = f'Of {self.stock.units} held. Selling them all closes the holding.'
        self.fields['proceeds'].initial = self.stock.value().amount
        self.fields['proceeds'].help_text = (f'In {self.currency}, after fees. At {self.stock.unit_price} a unit, '
                                             f'all units are worth {self.stock.value()}.')

    def clean_units(self):
        units = self.cleaned_data['units']
        if units > self.stock.units:
            raise ValidationError(f'Only {self.stock.units} units are held.')
        return units

    def clean_proceeds(self):
        return self.money('proceeds')


class StockDividendForm(StockFormMixin, forms.Form):
    amount = amount_field()
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid into')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)

    def clean_amount(self):
        return self.money('amount')


class StockPriceForm(StockFormMixin, forms.Form):
    price = amount_field(label='Price per unit')
    timestamp = date_time_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['price'].help_text = f'In {self.currency}. It is now {self.stock.unit_price}.'

    def clean_price(self):
        price = self.money('price')
        if price == self.stock.unit_price:
            raise ValidationError('That is the current price.')
        return price


class StockReverseForm(StockFormMixin, forms.Form):
    timestamp = date_time_field()
    reason = forms.CharField(max_length=200, help_text='Why the entry is being undone.')

    def __init__(self, *args, **kwargs):
        self.entry = kwargs.pop('entry')
        super().__init__(*args, **kwargs)

    def clean_timestamp(self):
        timestamp = self.cleaned_data['timestamp']
        if timestamp < self.entry.timestamp:
            raise ValidationError(f'The reversal cannot be dated before the entry '
                                  f'({timezone.localtime(self.entry.timestamp):%Y-%m-%d %H:%M}).')
        return timestamp


class StockPricesForm(forms.Form):
    """Update the price of every holding at once: one field per holding."""
    timestamp = date_time_field('Prices as of')

    def __init__(self, *args, **kwargs):
        self.stocks = list(kwargs.pop('stocks'))
        super().__init__(*args, **kwargs)
        for stock in self.stocks:
            self.fields[f'price_{stock.pk}'] = forms.DecimalField(
                label=f'{stock} ({stock.units} units)', max_digits=12, decimal_places=2,
                min_value=Decimal('0.01'), initial=stock.unit_price.amount, widget=forms.NumberInput(),
                help_text=f'{stock.unit_cost.currency}')

    def changed_prices(self):
        """[(stock, new price)] for holdings whose price was changed."""
        changes = []
        for stock in self.stocks:
            price = Money(self.cleaned_data[f'price_{stock.pk}'], stock.unit_price.currency)
            if price != stock.unit_price:
                changes.append((stock, price))
        return changes


class LiabilityCreateForm(forms.ModelForm):
    """Borrow money into a savings account."""
    date = date_time_field('Date borrowed')
    terminal_date = forms.DateTimeField(label='Due by', widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
                                        initial=lambda: timezone.now() + datetime.timedelta(days=365))
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid into')

    class Meta:
        model = BorrowedFund
        fields = ['source', 'borrowed_amount', 'settlement_amount', 'date', 'terminal_date', 'savings_account',
                  'host_country', 'description']
        labels = {'source': 'Lender', 'borrowed_amount': 'Amount borrowed', 'settlement_amount': 'Total to repay'}
        help_texts = {'settlement_amount': 'The amount borrowed plus the interest agreed.'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')
        savings_account = kwargs.pop('savings_account', None)
        super().__init__(*args, **kwargs)
        self.fields['savings_account'].queryset = Saving.objects.filter(owner=self.user)
        if savings_account is not None:
            currency = str(savings_account.value.currency)
            # The view swaps in its own location field, so preset through `initial`
            self.initial.setdefault('savings_account', savings_account.pk)
            self.initial.setdefault('borrowed_amount', [None, currency])
            self.initial.setdefault('settlement_amount', [None, currency])
            self.initial.setdefault('host_country', savings_account.host_country)

    def clean(self):
        cleaned_data = super().clean()
        amount, settle = cleaned_data.get('borrowed_amount'), cleaned_data.get('settlement_amount')
        savings = cleaned_data.get('savings_account')
        start, due = cleaned_data.get('date'), cleaned_data.get('terminal_date')
        if amount is not None:
            if amount.amount <= 0:
                self.add_error('borrowed_amount', 'Enter an amount above zero.')
            elif savings is not None and savings.value.currency != amount.currency:
                self.add_error('savings_account', f'Choose an account in {amount.currency}.')
            if settle is not None:
                if settle.currency != amount.currency:
                    self.add_error('settlement_amount', f'Use the same currency as the amount borrowed.')
                elif settle < amount:
                    self.add_error('settlement_amount', 'Cannot be less than the amount borrowed.')
        if start and due and due < start:
            self.add_error('terminal_date', 'The due date cannot be before the loan date.')
        return cleaned_data


class LiabilityUpdateForm(forms.ModelForm):
    """Edit the details. Amounts change through repay, borrow more, charge or forgive so
    the ledger keeps track of them."""
    terminal_date = forms.DateTimeField(label='Due by', widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}))

    class Meta:
        model = BorrowedFund
        fields = ['source', 'terminal_date', 'host_country', 'description']
        labels = {'source': 'Lender'}

    def __init__(self, *args, **kwargs):
        kwargs.pop('loan', None)
        kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial['terminal_date'] = timezone.localtime(self.instance.terminal_date).strftime('%Y-%m-%dT%H:%M')

    def clean_terminal_date(self):
        due = self.cleaned_data['terminal_date']
        if due < self.instance.date:
            raise ValidationError('The due date cannot be before the loan date.')
        return due


class LiabilityFormMixin:
    """Forms for one loan: amounts are in its currency, cash moves through the owner's
    savings accounts in that currency."""
    paying_out = False      # whether the savings account pays (needs the funds)
    within_balance = False  # whether the amount comes off what is owed (can't exceed it)

    def __init__(self, *args, **kwargs):
        self.loan = kwargs.pop('loan')
        self.user = kwargs.pop('user')
        super().__init__(*args, **kwargs)
        self.currency = self.loan.settlement_amount.currency
        if 'savings_account' in self.fields:
            qs = Saving.objects.filter(owner=self.user, value_currency=self.currency)
            self.fields['savings_account'].queryset = qs
            self.fields['savings_account'].initial = qs.first()
        if 'amount' in self.fields and not self.fields['amount'].help_text:
            self.fields['amount'].help_text = f'In {self.currency}. {self.loan.settlement_amount} is owed.'

    def clean_amount(self):
        amount = Money(self.cleaned_data['amount'], self.currency)
        if self.within_balance and amount > self.loan.settlement_amount:
            raise ValidationError(f'Only {self.loan.settlement_amount} is owed.')
        return amount

    def clean(self):
        cleaned_data = super().clean()
        amount, savings = cleaned_data.get('amount'), cleaned_data.get('savings_account')
        if self.paying_out and amount is not None and savings is not None and savings.value < amount:
            self.add_error('amount', f'Insufficient funds: {savings.holder} has {savings.value}.')
        return cleaned_data


class LiabilityRepayForm(LiabilityFormMixin, forms.Form):
    paying_out = within_balance = True
    amount = amount_field()
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid from')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['amount'].initial = self.loan.settlement_amount.amount


class LiabilityBorrowMoreForm(LiabilityFormMixin, forms.Form):
    amount = amount_field(help_text='Added to what is owed. Record any interest on it as a charge.')
    savings_account = SavingsAccountField(queryset=Saving.objects.none(), label='Paid into')
    timestamp = date_time_field()
    description = forms.CharField(max_length=200, required=False)


class LiabilityChargeForm(LiabilityFormMixin, forms.Form):
    amount = amount_field(help_text='Interest, a penalty or a fee added to what is owed. No cash moves.')
    timestamp = date_time_field()
    reason = forms.CharField(max_length=200)


class LiabilityForgiveForm(LiabilityFormMixin, forms.Form):
    within_balance = True
    amount = amount_field(help_text='Taken off what is owed without paying it, e.g. a discount '
                                    'for settling early. No cash moves.')
    timestamp = date_time_field()
    reason = forms.CharField(max_length=200)


class LiabilityReverseForm(LiabilityFormMixin, forms.Form):
    timestamp = date_time_field()
    reason = forms.CharField(max_length=200, help_text='Why the entry is being undone.')

    def __init__(self, *args, **kwargs):
        self.entry = kwargs.pop('entry')
        super().__init__(*args, **kwargs)

    def clean_timestamp(self):
        timestamp = self.cleaned_data['timestamp']
        if timestamp < self.entry.timestamp:
            raise ValidationError(f'The reversal cannot be dated before the entry '
                                  f'({timezone.localtime(self.entry.timestamp):%Y-%m-%d %H:%M}).')
        return timestamp

class AccountMoveForm(forms.ModelForm):
    """Money taken out of (RewardFund) or put into (InjectFund) one account, in its currency."""
    date = date_time_field()
    paying_out = False

    def __init__(self, *args, **kwargs):
        self.account = kwargs.pop('account')
        super().__init__(*args, **kwargs)
        currency = str(self.account.value.currency)
        self.initial.setdefault('amount', [None, currency])
        self.fields['amount'].help_text = f'In {currency}.'
        self.fields['description'].required = False

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount.currency != self.account.value.currency:
            raise ValidationError(f'Enter it in {self.account.value.currency}, the account\'s currency.')
        if amount.amount <= 0:
            raise ValidationError('Enter an amount above zero.')
        if self.paying_out and amount > self.account.value:
            raise ValidationError(f'Insufficient funds: {self.account.holder} has {self.account.value}.')
        return amount


class RewardFundForm(AccountMoveForm):
    paying_out = True

    class Meta:
        model = RewardFund
        fields = ['amount', 'date', 'description']
        labels = {'description': 'What it was for'}


class InjectFundForm(AccountMoveForm):

    class Meta:
        model = InjectFund
        fields = ['amount', 'date', 'description']
        labels = {'description': 'Where it came from', 'amount': 'Amount received'}


class SavingsCounterTransferForm(forms.Form):
    """Move money between two accounts in the same currency."""
    donor_account = AccountChoiceField(queryset=Saving.objects.none(), label='From')
    receiver_account = AccountChoiceField(queryset=Saving.objects.none(), label='To')
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                                help_text='In the accounts\' currency.')
    date = date_time_field()

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user')
        source = kwargs.pop('source', None)
        super().__init__(*args, **kwargs)
        queryset = Saving.objects.filter(owner=user).order_by('value_currency', 'holder')
        self.fields['donor_account'].queryset = queryset
        self.fields['receiver_account'].queryset = queryset
        if source is not None:
            self.initial.setdefault('donor_account', source.pk)

    def clean(self):
        cleaned_data = super().clean()
        donor, receiver, amount = (cleaned_data.get(k) for k in ('donor_account', 'receiver_account', 'amount'))
        if None in (donor, receiver, amount):
            return cleaned_data
        if donor == receiver:
            self.add_error('receiver_account', 'Choose a different account to move the money to.')
        elif donor.value.currency != receiver.value.currency:
            self.add_error('receiver_account', f'Choose an account in {donor.value.currency}. '
                                               f'To change currency, use Convert.')
        elif donor.value.amount < amount:
            self.add_error('amount', f'Insufficient funds: {donor.holder} has {donor.value}.')
        else:
            cleaned_data['amount'] = Money(amount, donor.value.currency)
        return cleaned_data


class NetworthPreferenceForm(forms.ModelForm):
    """Edit user-controlled preference fields for the networth module."""

    class Meta:
        model = Preference
        fields = [
            'forecast_period_months',
            'forecast_rate_stock',
            'forecast_rate_business',
            'forecast_rate_fixed_asset',
            'email_report_enabled',
        ]
        labels = {
            'forecast_period_months':    'Default forecast period (months)',
            'forecast_rate_stock':       'Stock annual growth rate (%)',
            'forecast_rate_business':    'Business annual growth rate (%)',
            'forecast_rate_fixed_asset': 'Fixed asset annual growth rate (%)',
            'email_report_enabled':      'Receive daily financial email report',
        }
        widgets = {
            'forecast_period_months': forms.NumberInput(
                attrs={'class': 'form-control', 'min': 1, 'max': 360}),
            'forecast_rate_stock': forms.NumberInput(
                attrs={'class': 'form-control', 'min': 0, 'max': 200, 'step': '0.5'}),
            'forecast_rate_business': forms.NumberInput(
                attrs={'class': 'form-control', 'min': 0, 'max': 200, 'step': '0.5'}),
            'forecast_rate_fixed_asset': forms.NumberInput(
                attrs={'class': 'form-control', 'min': 0, 'max': 200, 'step': '0.5'}),
        }

    def clean_forecast_period_months(self):
        v = self.cleaned_data['forecast_period_months']
        if v < 1 or v > 360:
            raise forms.ValidationError('Period must be between 1 and 360 months.')
        return v

    def clean_forecast_rate_stock(self):
        v = self.cleaned_data['forecast_rate_stock']
        if v < 0 or v > 200:
            raise forms.ValidationError('Rate must be between 0 and 200%.')
        return v

    def clean_forecast_rate_business(self):
        v = self.cleaned_data['forecast_rate_business']
        if v < 0 or v > 200:
            raise forms.ValidationError('Rate must be between 0 and 200%.')
        return v

    def clean_forecast_rate_fixed_asset(self):
        v = self.cleaned_data['forecast_rate_fixed_asset']
        if v < 0 or v > 200:
            raise forms.ValidationError('Rate must be between 0 and 200%.')
        return v


ATTACHMENT_MAX_BYTES = 5 * 1024 * 1024
# What an attachment may be, told by its first bytes rather than its name
ATTACHMENT_SIGNATURES = [
    (b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'), (b'GIF87a', 'image/gif'),
    (b'GIF89a', 'image/gif'), (b'%PDF-', 'application/pdf'),
]


def attachment_type(data):
    for signature, content_type in ATTACHMENT_SIGNATURES:
        if data.startswith(signature):
            return content_type
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


class InfoNoteAttachmentMixin:
    """An optional upload (image or PDF, up to 5 MB) stored on the note itself; on a note
    that has one, a box to remove it."""

    def add_attachment_fields(self):
        self.fields['upload'] = forms.FileField(
            required=False, label='Attachment',
            help_text='An image or PDF, up to 5 MB.' + (' Replaces the current one.' if self.instance.has_attachment else ''),
            widget=forms.ClearableFileInput(attrs={'class': 'form-control-file', 'accept': 'image/*,application/pdf'}))
        if self.instance.has_attachment:
            self.fields['remove_attachment'] = forms.BooleanField(
                required=False, label=f'Remove {self.instance.attachment_name}')

    def clean_upload(self):
        upload = self.cleaned_data.get('upload')
        if not upload:
            return None
        if upload.size > ATTACHMENT_MAX_BYTES:
            raise ValidationError('The file is over 5 MB.')
        data = upload.read()
        content_type = attachment_type(data)
        if content_type is None:
            raise ValidationError('Attach an image (PNG, JPEG, GIF, WebP) or a PDF.')
        return {'name': upload.name[-200:], 'type': content_type, 'data': data}

    def apply_attachment(self, note):
        upload = self.cleaned_data.get('upload')
        if upload:
            note.attachment_name, note.attachment_type, note.attachment_data = upload['name'], upload['type'], upload['data']
        elif self.cleaned_data.get('remove_attachment'):
            note.attachment_name, note.attachment_type, note.attachment_data = '', '', None
        return note


class InfoNoteForm(InfoNoteAttachmentMixin, forms.ModelForm):
    class Meta:
        model = InfoNote
        fields = ['title', 'content', 'priority', 'category', 'status']
        labels = {'content': 'Details'}
        widgets = {
            'title': forms.TextInput(attrs={'placeholder': 'What needs doing or deciding'}),
            'content': forms.Textarea(attrs={'rows': 5, 'placeholder': 'Details of the discussion or issue'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_attachment_fields()


class InfoNoteResolveForm(InfoNoteAttachmentMixin, forms.ModelForm):
    class Meta:
        model = InfoNote
        fields = ['resolution_note']
        labels = {'resolution_note': 'What was done'}
        widgets = {
            'resolution_note': forms.Textarea(attrs={
                'rows': 4, 'placeholder': 'What was actually done, against what was planned'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_attachment_fields()
        self.fields['upload'].help_text = 'A screenshot or confirmation: an image or PDF, up to 5 MB.'

