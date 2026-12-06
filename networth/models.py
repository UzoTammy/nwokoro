import calendar
from babel.numbers import format_percent
from dataclasses import dataclass, field
from decimal import Decimal
from django.db import models, transaction as db_transaction
from djmoney.models.fields import MoneyField
from djmoney.money import Money
from account.models import User
from django.utils import timezone
from datetime import date, datetime, time


class ExchangeRate(models.Model):
    base_currency = models.CharField(max_length=3)
    target_currency = models.CharField(max_length=3)
    rate = models.FloatField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.base_currency} to {self.target_currency}: {self.rate}"

# Assets
class Saving(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_savings")
    holder = models.CharField(max_length=50)
    value = MoneyField(max_digits=12, decimal_places=2)
    host_country = models.CharField(max_length=30)
    date = models.DateField(default=date.today)
    category = models.CharField(max_length=30, default='TFSA')
    description = models.CharField(max_length=250, default='')


    def __str__(self):
        return f'Savings: {self.value}'

    def to_usd(self):
        exchange_rate_qs = ExchangeRate.objects.all()
        value = self.value / exchange_rate_qs.get(target_currency=self.value_currency).rate
        return Money(value.amount, 'USD')
    

    def create_investment(self, holder, principal, rate, start_date, duration, category,
                          host_country=None, description=''):
        """Put `principal` from this account into a fixed-term investment."""
        return Investment.open(
            savings_account=self, holder=holder, principal=principal, rate=rate, start_date=start_date,
            duration=duration, category=category, host_country=host_country or self.host_country,
            description=description)

    def create_stock(self, holder, units, unit_cost, unit_price, date_bought, stock_type,
                     host_country=None, description=''):
        """Buy a stock holding with money from this account, at `unit_cost` a unit."""
        return Stock.acquire(owner=self.owner, holder=holder, stock_type=stock_type, units=units,
                             price=unit_cost, date=date_bought, host_country=host_country or self.host_country,
                             description=description, savings_account=self)

    def create_business(self, name, shares, unit_cost, date, host_country=None):
        """Start a business funded from this account. `host_country` is where the business
        is (independent of currency); it defaults to this account's location.
        Returns the new business."""
        timestamp = timezone.make_aware(datetime.combine(date, time()))

        with db_transaction.atomic():
            business = Business.objects.create(
                owner = self.owner,
                name = name,
                shares = shares,
                unit_cost = unit_cost,
                date = date,
                host_country = host_country or self.host_country,
            )

            BusinessTransaction.objects.create(
                user = self.owner,
                business = business,
                amount = business.capital(),
                description = f'Funds from {self.holder} on {date}',
                timestamp = timestamp,
                transaction_type = 'CR',
                kind = BusinessTransaction.FUND,
            )

            self.value -= business.capital()
            self.save()

            SavingsTransaction.objects.create(
                user = self.owner,
                savings = self,
                amount = business.capital(),
                description = f'Funds to {business.name} on {date}',
                timestamp = timestamp,
                transaction_type = 'DR'
            )
        return business

    def create_fixed_asset(self, name, value, date, host_country=None, description='', growth_rate=0):
        """Buy a fixed asset with money from this account."""
        return FixedAsset.acquire(
            owner=self.owner, name=name, value=value, date=date,
            host_country=host_country or self.host_country,
            description=description, growth_rate=growth_rate, savings_account=self,
        )

    def borrow(self, source, amount, settlement_amount, date, terminal_date, description, host_country=None):
        """Borrow money into this account."""
        return BorrowedFund.take(
            owner=self.owner, source=source, amount=amount, settlement_amount=settlement_amount,
            date=date, terminal_date=terminal_date, host_country=host_country or self.host_country,
            description=description, savings_account=self,
        )

    def fund_transfer(self, donor, amount: Money, when):
        """Move `amount` into this account from `donor` (same currency). `when` is a
        datetime, or a date (taken as the start of that day)."""
        timestamp = as_aware_datetime(when)
        with db_transaction.atomic():
            self.value += amount
            self.save()
            donor.value -= amount
            donor.save()
            SavingsTransaction.objects.create(
                user=self.owner, savings=self, amount=amount, timestamp=timestamp, transaction_type='CR',
                description=f'Transfer from {donor.holder}')
            SavingsTransaction.objects.create(
                user=self.owner, savings=donor, amount=amount, timestamp=timestamp, transaction_type='DR',
                description=f'Transfer to {self.holder}')

    def update_holders(self):
        # get all holders in savings
        holders = Saving.objects.filter(owner=self.owner).values_list('holder', flat=True).distinct()
        self.owner.preference.savings_holders = list(holders)
        self.owner.preference.save()

    def convert_fund(self, receiver, amount: Money, converted_amount: Money, when=None):
        """Change `amount` from this account into `converted_amount` in `receiver`, an
        account in another currency."""
        timestamp = as_aware_datetime(when or timezone.now())
        with db_transaction.atomic():
            self.value -= amount
            self.save()
            receiver.value += converted_amount
            receiver.save()
            SavingsTransaction.objects.create(
                user=self.owner, savings=self, amount=amount, timestamp=timestamp, transaction_type='DR',
                description=f'Converted to {converted_amount} in {receiver.holder}')
            SavingsTransaction.objects.create(
                user=self.owner, savings=receiver, amount=converted_amount, timestamp=timestamp,
                transaction_type='CR', description=f'Converted from {amount} in {self.holder}')

    def ledger(self, limit=None):
        """The account's entries, newest first, each with the balance just after it.
        Balances are worked back from the current balance, so they always end at it."""
        entries = self.savings_transactions.order_by('-timestamp', '-pk')
        if limit:
            entries = entries[:limit]
        rows, balance = [], self.value
        for entry in entries:
            rows.append({'entry': entry, 'balance': balance})
            if balance is None or entry.amount.currency != balance.currency:
                balance = None        # an old entry in another currency: earlier balances unknown
            else:
                balance = balance - entry.amount if entry.transaction_type == 'CR' else balance + entry.amount
        return rows

    def flows(self, year):
        """Money into and out of the account in `year`: {'in': Money, 'out': Money}."""
        totals = {'in': Money(0, self.value.currency), 'out': Money(0, self.value.currency)}
        for entry in self.savings_transactions.filter(timestamp__year=year):
            if entry.amount.currency == self.value.currency:
                totals['in' if entry.transaction_type == 'CR' else 'out'] += entry.amount
        return totals


def as_aware_datetime(when):
    """A timezone-aware datetime from a date (start of the day) or a naive datetime."""
    if not isinstance(when, datetime):
        when = datetime.combine(when, time())
    return when if timezone.is_aware(when) else timezone.make_aware(when)


class Investment(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    holder = models.CharField(max_length=30)
    principal = MoneyField(max_digits=12, decimal_places=2)
    rate = models.FloatField()
    start_date = models.DateField(default=date.today)
    duration = models.PositiveSmallIntegerField()
    host_country = models.CharField(max_length=30)
    category = models.CharField(max_length=30, default='GIC')
    is_active = models.BooleanField(default=True)
    description = models.CharField(max_length=250, default='')

    def __str__(self):
        return f'I: {self.principal}-{self.holder}-{self.duration} days'
    
    def to_usd(self):
        exchange_rate_qs = ExchangeRate.objects.all()
        principal = self.principal / exchange_rate_qs.get(target_currency=self.principal_currency).rate
        return Money(principal.amount, 'USD')

    def maturity(self)->date:
        return self.start_date + timezone.timedelta(days=self.duration)

    def is_matured(self)->bool:
        if date.today() > self.maturity():
            return True
        return False
    

    def due_in_days(self)->int:
        return (self.maturity() - date.today()).days
    
    def daily_roi(self):
        return (self.principal * Decimal(self.rate/100) ) / Decimal((365.25))
    
    def roi(self, date=None):
        if date is None or date > self.maturity():
            duration = self.duration
        else:
            duration = self.duration - (self.maturity() - date).days
        return self.daily_roi() * Decimal(duration)
    
    def present_roi(self):
        if self.due_in_days() <= 0:
            return self.roi()
        return self.daily_roi() * (self.duration - self.due_in_days())

    DUE_SOON_DAYS = 30

    def is_due_soon(self) -> bool:
        return self.is_active and 0 < self.due_in_days() <= self.DUE_SOON_DAYS

    def needs_action(self) -> bool:
        """Still open on or after its maturity date: roll it over or close it."""
        return self.is_active and self.due_in_days() <= 0

    def value_at_maturity(self) -> Money:
        return self.principal + self.roi()

    def ledger(self):
        return list(self.investment_transactions.order_by('timestamp', 'pk'))

    def closing_entry(self):
        """The DR entry that closed it (terminated or rolled over), if any."""
        return self.investment_transactions.filter(transaction_type='DR').order_by('-timestamp', '-pk').first()

    def earned(self):
        """Interest it earned: what it closed at less its principal. None while open."""
        entry = self.closing_entry()
        return entry.amount - self.principal if entry else None

    @classmethod
    def open(cls, savings_account, holder, principal, rate, start_date, duration, category, host_country,
             description=''):
        """Fund a new investment from savings. Entries are dated the start of `start_date`."""
        if principal.currency != savings_account.value.currency:
            raise ValueError(f'{savings_account.holder} holds {savings_account.value.currency}, '
                             f'not {principal.currency}')
        if principal.amount <= 0:
            raise ValueError('Principal must be more than zero')
        if savings_account.value < principal:
            raise ValueError(f'Insufficient funds: {savings_account.holder} has {savings_account.value}')
        timestamp = start_of_day(start_date)
        with db_transaction.atomic():
            investment = cls.objects.create(
                owner=savings_account.owner, holder=holder, principal=principal, rate=rate,
                start_date=start_date, duration=duration, host_country=host_country, category=category,
                description=description)
            InvestmentTransaction.objects.create(
                user=investment.owner, investment=investment, amount=principal, timestamp=timestamp,
                transaction_type='CR', description=f'Invested from {savings_account.holder}')
            savings_account.value -= principal
            savings_account.save()
            SavingsTransaction.objects.create(
                user=investment.owner, savings=savings_account, amount=principal, timestamp=timestamp,
                transaction_type='DR', description=f'Invested in {holder} ({category}, {duration} days)')
        return investment

    def _check_open(self):
        if not self.is_active:
            raise ValueError('This investment is already closed')

    def rollover(self, start_date, rate, duration, interest: Money, reinvest_interest=True, savings_account=None):
        """Close this term and start the next one on `start_date`. This one closes with a DR
        of principal + `interest` (so the interest counts as earned); the new term opens with
        a CR of its principal: principal + interest if reinvested, otherwise just the principal
        while the interest is paid into `savings_account`. Returns the new investment."""
        self._check_open()
        if interest.amount < 0:
            raise ValueError('Interest cannot be negative')
        if not reinvest_interest and savings_account is None:
            raise ValueError('Choose the savings account the interest is paid into')
        timestamp = start_of_day(start_date)
        new_principal = self.principal + interest if reinvest_interest else self.principal
        with db_transaction.atomic():
            self.is_active = False
            self.save()
            InvestmentTransaction.objects.create(
                user=self.owner, investment=self, amount=self.principal + interest, timestamp=timestamp,
                transaction_type='DR', description=f'Rolled over on {start_date}: principal and {interest} interest')
            new = Investment.objects.create(
                owner=self.owner, holder=self.holder, principal=new_principal, rate=rate, start_date=start_date,
                duration=duration, host_country=self.host_country, category=self.category,
                description=self.description)
            InvestmentTransaction.objects.create(
                user=self.owner, investment=new, amount=new_principal, timestamp=timestamp, transaction_type='CR',
                description=('Principal and interest rolled over' if reinvest_interest
                             else 'Principal rolled over; interest paid to savings'))
            if not reinvest_interest and interest.amount:
                savings_account.value += interest
                savings_account.save()
                SavingsTransaction.objects.create(
                    user=self.owner, savings=savings_account, amount=interest, timestamp=timestamp,
                    transaction_type='CR', description=f'Interest from {self.holder} ({self.category})')
        return new

    def terminate(self, amount, savings, timestamp):
        """Close the investment, paying `amount` (principal plus interest, or less after a
        penalty) into savings."""
        self._check_open()
        with db_transaction.atomic():
            self.is_active = False
            self.save()
            InvestmentTransaction.objects.create(
                user=self.owner, investment=self, amount=amount, timestamp=timestamp, transaction_type='DR',
                description=f'Closed: paid into {savings.holder}')
            savings.value += amount
            savings.save()
            SavingsTransaction.objects.create(
                user=self.owner, savings=savings, amount=amount, timestamp=timestamp, transaction_type='CR',
                description=f'Proceeds of {self.holder} ({self.category})')

    def update_holders(self):
        # get all holders in savings
        holders = Investment.objects.filter(owner=self.owner).values_list('holder', flat=True).distinct()
        self.owner.preference.investment_holders = list(holders)
        self.owner.preference.save()


class Stock(models.Model):
    """A holding of shares or fund units. `unit_cost` is the average cost of a unit held,
    `unit_price` its latest price; the holding is worth units x price. Selling every unit
    closes it (`date_sold`)."""
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_stocks")
    holder = models.CharField(max_length=30)
    units = models.PositiveIntegerField()
    unit_cost = MoneyField(max_digits=12, decimal_places=2)
    unit_price = MoneyField(max_digits=12, decimal_places=2)
    host_country = models.CharField(max_length=30)
    date_bought = models.DateTimeField(default=timezone.now)
    date_sold = models.DateTimeField(default=None, blank=True, null=True)
    stock_type = models.CharField(max_length=30, default='TFSA')
    description = models.CharField(max_length=250, default='', blank=True)

    def __str__(self):
        return f'{self.holder} {self.stock_type}'

    def is_active(self):
        return self.date_sold is None

    def value(self):
        """What the holding is worth at the latest price."""
        return self.unit_price * self.units

    current_worth = value

    def cost(self):
        """What the units held cost."""
        return self.unit_cost * self.units

    def gain(self):
        return self.value() - self.cost()

    def gain_pct(self):
        cost = self.cost()
        if not cost.amount:
            return None
        return (self.gain().amount / cost.amount * 100).quantize(Decimal('0.1'))

    def to_usd(self):
        exchange_rate_qs = ExchangeRate.objects.all()
        value = self.value() / exchange_rate_qs.get(target_currency=self.unit_cost_currency).rate
        return Money(value.amount, 'USD')

    def update_holders(self):
        # get all holders in savings
        holders = Stock.objects.filter(owner=self.owner).values_list('holder', flat=True).distinct()
        self.owner.preference.stock_holders = list(holders)
        self.owner.preference.save()

    # --- buying ------------------------------------------------------------------

    @classmethod
    def acquire(cls, owner, holder, stock_type, units, price: Money, date, host_country, description='',
                savings_account=None):
        """Start a holding of `units` at `price` a unit. Bought with `savings_account`, the
        cost comes out of it; without one it is a holding already owned (e.g. moved in
        from elsewhere), and only its value is recorded."""
        if units <= 0:
            raise ValueError('Units must be more than zero')
        if price.amount <= 0:
            raise ValueError('Price must be more than zero')
        cost = price * units
        if savings_account is not None:
            check_account(savings_account, owner.pk, cost, paying_out=True)
        timestamp = date if isinstance(date, datetime) else start_of_day(date)

        with db_transaction.atomic():
            stock = cls.objects.create(owner=owner, holder=holder, stock_type=stock_type, units=units,
                                       unit_cost=price, unit_price=price, date_bought=timestamp, date_sold=None,
                                       host_country=host_country, description=description)
            source = (f'Bought with funds from {savings_account.holder}' if savings_account
                      else 'Recorded as already owned')
            stock._record(StockTransaction.BUY, 'CR', cost, timestamp, f'{source}: {units} units at {price}',
                          savings_account, 'DR', f'Purchase of {units} {stock} units at {price}',
                          units=units, unit_price=price.amount)
        return stock

    def _record(self, kind, entry_type, amount, timestamp, description,
                savings_account=None, savings_type=None, savings_description=None, **extra):
        """Write a ledger entry. With a savings account the cash moves there too: 'DR'
        takes it out of the account, 'CR' pays it in."""
        entry = StockTransaction(user=self.owner, stock=self, amount=amount, description=description,
                                 timestamp=timestamp, transaction_type=entry_type, kind=kind, **extra)
        if savings_account is not None:
            entry.savings_entry = SavingsTransaction.objects.create(
                user=self.owner, savings=savings_account, amount=amount,
                description=savings_description or f'{description} ({self})',
                timestamp=timestamp, transaction_type=savings_type)
            if savings_type == 'DR':
                savings_account.value -= amount
            else:
                savings_account.value += amount
            savings_account.save()
        entry.save()
        return entry

    def _check_open(self, amount: Money = None):
        if not self.is_active():
            raise ValueError(f'{self} has been sold')
        if amount is not None:
            if amount.currency != self.unit_cost.currency:
                raise ValueError(f'Amount must be in {self.unit_cost.currency}')
            if amount.amount <= 0:
                raise ValueError('Amount must be more than zero')

    def buy(self, units, price: Money, savings_account, timestamp, description=''):
        """Buy more units from savings. The average cost is recalculated and the price
        becomes the price paid."""
        self._check_open(price)
        if units <= 0:
            raise ValueError('Units must be more than zero')
        cost = price * units
        check_account(savings_account, self.owner_id, cost, paying_out=True)
        prior_cost, prior_price = self.unit_cost.amount, self.unit_price.amount
        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            total = self.unit_cost * self.units + cost
            self.units += units
            self.unit_cost = Money((total.amount / self.units).quantize(Decimal('0.01')), total.currency)
            self.unit_price = price
            self.save()
            return self._record(StockTransaction.BUY, 'CR', cost, timestamp,
                                f'Bought {units} units at {price}{note}', savings_account, 'DR',
                                units=units, unit_price=price.amount,
                                prior_unit_cost=prior_cost, prior_unit_price=prior_price)

    # --- selling and income ------------------------------------------------------

    def sell(self, units, proceeds: Money, savings_account, timestamp, description=''):
        """Sell `units` for `proceeds` (after fees) into savings. Selling every unit closes
        the holding. Returns the realised gain: proceeds less what those units cost."""
        self._check_open(proceeds)
        if not 0 < units <= self.units:
            raise ValueError(f'Sell between 1 and {self.units} units')
        check_account(savings_account, self.owner_id, proceeds)
        gain = proceeds - self.unit_cost * units
        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            self.units -= units
            if self.units == 0:
                self.date_sold = timestamp
            self.save()
            self._record(StockTransaction.SELL, 'DR', proceeds, timestamp,
                         f'Sold {units} units for {proceeds}{note}', savings_account, 'CR',
                         units=units, prior_unit_cost=self.unit_cost.amount, prior_unit_price=self.unit_price.amount)
        return gain

    def add_dividend(self, amount: Money, savings_account, timestamp, description=''):
        """A dividend or distribution paid into savings. The holding is unchanged."""
        self._check_open(amount)
        check_account(savings_account, self.owner_id, amount)
        note = f' ({description})' if description else ''
        return self._record(StockTransaction.DIVIDEND, 'CR', amount, timestamp, f'Dividend{note}',
                            savings_account, 'CR', f'Dividend from {self}{note}')

    def update_price(self, price: Money, timestamp):
        """Record the latest price. No cash moves. Returns the change in value."""
        self._check_open(price)
        if price == self.unit_price:
            raise ValueError('The price is unchanged')
        change = (price - self.unit_price) * self.units
        with db_transaction.atomic():
            prior = self.unit_price.amount
            self.unit_price = price
            self.save()
            self._record(StockTransaction.PRICE, 'CR' if change.amount >= 0 else 'DR', abs(change), timestamp,
                         f'Price {Money(prior, price.currency)} to {price}',
                         unit_price=price.amount, prior_unit_price=prior)
        return change

    # --- reading the ledger --------------------------------------------------------

    def ledger(self):
        """Entries oldest first, each with the units and value after it, worked out by
        replaying buys, sales and prices."""
        rows, units, price = [], 0, Decimal(0)
        currency = self.unit_cost.currency
        for entry in self.stock_transactions.select_related('reversed_by').order_by('timestamp', 'pk'):
            # A buy (CR) or the reversal of a sale (CR) adds units; a sale or undone buy (DR) removes them
            if entry.kind in (StockTransaction.BUY, StockTransaction.SELL) and entry.units:
                units += entry.units if entry.transaction_type == 'CR' else -entry.units
            if entry.unit_price is not None and entry.kind in (StockTransaction.BUY, StockTransaction.PRICE):
                price = entry.unit_price
            rows.append({'entry': entry, 'units': units, 'value': Money(price * units, currency)})
        return rows

    def _live_entries(self):
        """Entries still in effect: a reversed entry and its reversal cancel out."""
        return self.stock_transactions.filter(reverses__isnull=True, reversed_by__isnull=True)

    def income(self, year=None) -> dict:
        """Dividends and realised gains on sales, all time or in one calendar year."""
        zero = Money(0, self.unit_cost.currency)
        totals = {'dividends': zero, 'realised': zero}
        entries = self._live_entries().filter(kind__in=[StockTransaction.DIVIDEND, StockTransaction.SELL])
        if year is not None:
            entries = entries.filter(timestamp__year=year)
        for entry in entries:
            if entry.kind == StockTransaction.DIVIDEND:
                totals['dividends'] += entry.amount
            else:
                totals['realised'] += entry.realised_gain()
        totals['total'] = totals['dividends'] + totals['realised']
        return totals

    def price_date(self):
        """When the price was last set (a purchase or a price update)."""
        entry = (self.stock_transactions.filter(kind__in=[StockTransaction.BUY, StockTransaction.PRICE])
                 .order_by('-timestamp', '-pk').first())
        return entry.timestamp if entry else self.date_bought

    # --- undoing a mistake -------------------------------------------------------

    def reversible_entry(self):
        """The entry "Reverse" would undo: the latest still in effect, unless it is the
        first purchase. Works on a sold holding too, to undo the sale that closed it."""
        latest = self._live_entries().order_by('-timestamp', '-pk').first()
        if latest is None or latest.kind not in StockTransaction.REVERSIBLE:
            return None
        first = self.stock_transactions.order_by('timestamp', 'pk').first()
        return None if latest.pk == first.pk else latest

    def reverse_entry(self, entry, timestamp, reason):
        """Undo `entry` with an equal and opposite one, putting back the units, the cost,
        the price and the savings account it used. Returns the reversal entry."""
        if entry.stock_id != self.pk or entry != self.reversible_entry():
            raise ValueError('Only the latest entry can be reversed, and not the first purchase')

        savings_account = savings_type = None
        if entry.kind in StockTransaction.MOVES_CASH:
            if entry.savings_entry_id is None:
                raise ValueError('The savings entry this used is gone, so it cannot be reversed here')
            savings_account = entry.savings_entry.savings
            savings_type = 'CR' if entry.savings_entry.transaction_type == 'DR' else 'DR'
            if savings_type == 'DR' and savings_account.value < entry.amount:
                raise ValueError(f'Insufficient funds: {savings_account.holder} has {savings_account.value}')
        currency = self.unit_cost.currency
        extra = {'units': entry.units}

        with db_transaction.atomic():
            if entry.kind == StockTransaction.BUY:
                if entry.units > self.units:
                    raise ValueError('Those units have since been sold')
                self.units -= entry.units
                self.unit_cost = Money(entry.prior_unit_cost, currency)
                self.unit_price = Money(entry.prior_unit_price, currency)
                extra['unit_price'] = entry.prior_unit_price
            elif entry.kind == StockTransaction.SELL:
                self.units += entry.units
                self.date_sold = None
            elif entry.kind == StockTransaction.PRICE:
                self.unit_price = Money(entry.prior_unit_price, currency)
                extra['unit_price'] = entry.prior_unit_price
            self.save()
            return self._record(entry.kind, 'DR' if entry.transaction_type == 'CR' else 'CR', entry.amount,
                                timestamp, f'Reversal of "{entry.description}": {reason}',
                                savings_account, savings_type, reverses=entry, **extra)


def shift_years(day, years):
    """`day` moved by whole years; 29 Feb becomes 28 Feb in a non-leap year."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


@dataclass
class BusinessPeriod:
    """One financial year of a business, worked out from its ledger. All amounts are in
    the business's currency."""
    business: 'Business'
    start: date
    opening: Money                  # capital carried in from the year before (plow back)
    end: date | None = None         # date of the plow back or liquidation that closed it
    funded: Money = None            # FUND: money the business started with
    added: Money = None             # INJECT
    withdrawn: Money = None         # WITHDRAW
    revaluation: Money = None       # net REVALUE (unrealised, not earnings)
    kept: Money = None              # PLOWBACK: profit kept in the business
    paid_out: Money = None          # DIVIDEND: profit paid into savings
    exit_gain: Money = None         # liquidation payout minus the capital just before it
    closing: Money = None
    liquidated: bool = False

    def __post_init__(self):
        zero = Money(0, self.opening.currency)
        for name in ('funded', 'added', 'withdrawn', 'revaluation', 'kept', 'paid_out', 'exit_gain', 'closing'):
            if getattr(self, name) is None:
                setattr(self, name, zero)

    @property
    def capital_in(self):
        """Capital the year had to work with: carried in, plus money put in."""
        return self.opening + self.funded + self.added

    @property
    def earnings(self):
        return self.kept + self.paid_out + self.exit_gain

    @property
    def return_pct(self):
        """Earnings as a percentage of capital_in, to one decimal place."""
        if self.capital_in.amount <= 0:
            return None
        return (self.earnings.amount / self.capital_in.amount * 100).quantize(Decimal('0.1'))


class Business(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    date = models.DateField(default=timezone.now)
    shares = models.PositiveIntegerField()
    unit_cost = MoneyField(max_digits=12, decimal_places=2)
    host_country = models.CharField(max_length=2)
    description = models.CharField(max_length=250, default='')
    is_active = models.BooleanField(default=True)
    # Each row is one financial year; re-capitalizing starts the next year's row
    previous = models.OneToOneField('self', null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='next_year')


    def __str__(self):
        return self.name
    
    class Meta:
        verbose_name = 'Business'

    def capital(self)->Money:
        return self.shares * self.unit_cost
    
    def to_usd(self):
        exchange_rate_qs = ExchangeRate.objects.all()
        value = self.capital() / exchange_rate_qs.get(target_currency=self.unit_cost_currency).rate
        return Money(value.amount, 'USD')

    def update_holders(self):
        # get all holders in savings
        holders = Business.objects.filter(owner=self.owner).values_list('name', flat=True).distinct()
        self.owner.preference.business_holders = list(holders)
        self.owner.preference.save()

    def plow_back(self, profit: Money, timestamp):
        """Close the current financial year by keeping its profit in the business: the unit
        cost goes up (shares stay the same) and the business moves on to its next year.
        Returns the new start date."""
        if not self.is_active:
            raise ValueError(f'{self.name} has been liquidated')
        if profit.amount <= 0:
            raise ValueError('Profit to plow back must be more than zero')
        if timestamp.date() < self.date:
            raise ValueError(f'The year being closed started on {self.date}')
        unit_cost = self.unit_cost_for(self.capital() + profit)

        year_start = self.date
        with db_transaction.atomic():
            self.unit_cost = unit_cost
            self.date = self.next_year_start()
            self.save()
            BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=profit,
                description=f'Plow back of profit for the year from {year_start}',
                timestamp=timestamp,
                transaction_type='CR',
                kind=BusinessTransaction.PLOWBACK,
            )
        return self.date

    def distribute(self, amount: Money, savings_account, timestamp, description=''):
        """Pay profit out of the business into savings. Capital stays the same."""
        if not self.is_active:
            raise ValueError(f'{self.name} has been liquidated')
        if amount.amount <= 0:
            raise ValueError('Amount must be more than zero')
        if savings_account.owner_id != self.owner_id or savings_account.value.currency != amount.currency:
            raise ValueError(f'Pay into one of your own {amount.currency} savings accounts')

        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            entry = BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=amount,
                description=f'Profit distribution from {self.name}{note}',
                timestamp=timestamp,
                transaction_type='DR',
                kind=BusinessTransaction.DIVIDEND,
            )
            entry.savings_entry = SavingsTransaction.objects.create(
                user=self.owner,
                savings=savings_account,
                amount=amount,
                description=f'Profit distribution from {self.name}{note}',
                timestamp=timestamp,
                transaction_type='CR'
            )
            entry.save(update_fields=['savings_entry'])
            savings_account.value += amount
            savings_account.save()

    def liquidate(self, **form_data):
        """Close the business: pay capital +/- the profit or loss into a savings account and
        take the business off the books. Returns the amount paid out."""
        if not self.is_active:
            raise ValueError(f'{self.name} has already been liquidated')

        if form_data['return_type'] == 'P':
            amount = self.capital() + form_data['value']
        else:
            amount = self.capital() - form_data['value']
        if amount.amount < 0:
            raise ValueError('A loss cannot exceed the capital')

        savings_account = form_data['savings_account']
        timestamp = form_data['timestamp']

        with db_transaction.atomic():
            BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=amount,
                description=f"Liquidation of {self.name}",
                timestamp=timestamp,
                transaction_type='DR',
                kind=BusinessTransaction.LIQUIDATE,
            )

            SavingsTransaction.objects.create(
                user=self.owner,
                savings=savings_account,
                amount=amount,
                description=f'Liquidation of {self.name}',
                timestamp=timestamp,
                transaction_type='CR'
            )

            savings_account.value += amount
            savings_account.save()

            # Its value now sits in savings; leaving it active would count it twice
            self.is_active = False
            self.save()

        return amount

        
    def shares_for(self, amount: Money) -> int:
        """Number of whole shares worth `amount` at the current unit cost. Capital only
        moves in whole shares, so the business ledger, the savings movement and the
        change in capital always agree to the cent."""
        if amount.currency != self.unit_cost.currency:
            raise ValueError(f'Amount must be in {self.unit_cost.currency}')
        shares, remainder = divmod(amount.amount, self.unit_cost.amount)
        if remainder or shares <= 0:
            raise ValueError(f'Amount must be a whole multiple of the unit cost ({self.unit_cost})')
        return int(shares)

    def withdraw(self, amount: Money, savings_account, timestamp, description=''):
        """Take capital out of the business into a savings account. Shares go down;
        the unit cost stays the same."""
        if not self.is_active:
            raise ValueError(f'{self.name} has been liquidated')
        shares = self.shares_for(amount)
        if shares >= self.shares:
            raise ValueError('Withdrawing all the capital is a liquidation')
        if savings_account.owner_id != self.owner_id or savings_account.value.currency != amount.currency:
            raise ValueError(f'Pay into one of your own {amount.currency} savings accounts')

        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            self.shares -= shares
            self.save()

            entry = BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=amount,
                description=f'Capital withdrawal from {self.name}{note}',
                timestamp=timestamp,
                transaction_type='DR',
                kind=BusinessTransaction.WITHDRAW,
            )

            entry.savings_entry = SavingsTransaction.objects.create(
                user=self.owner,
                savings=savings_account,
                amount=amount,
                description=f'Capital withdrawal from {self.name}{note}',
                timestamp=timestamp,
                transaction_type='CR'
            )
            entry.save(update_fields=['savings_entry'])

            savings_account.value += amount
            savings_account.save()

    def inject(self, amount: Money, savings_account, timestamp, description=''):
        """Put more capital into the business from a savings account. Shares go up;
        the unit cost stays the same."""
        if not self.is_active:
            raise ValueError(f'{self.name} has been liquidated')
        shares = self.shares_for(amount)
        if savings_account.owner_id != self.owner_id or savings_account.value.currency != amount.currency:
            raise ValueError(f'Fund it from one of your own {amount.currency} savings accounts')
        if savings_account.value < amount:
            raise ValueError(f'Insufficient funds in {savings_account}')

        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            self.shares += shares
            self.save()

            entry = BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=amount,
                description=f'Capital injection into {self.name}{note}',
                timestamp=timestamp,
                transaction_type='CR',
                kind=BusinessTransaction.INJECT,
            )

            entry.savings_entry = SavingsTransaction.objects.create(
                user=self.owner,
                savings=savings_account,
                amount=amount,
                description=f'Capital injection into {self.name}{note}',
                timestamp=timestamp,
                transaction_type='DR'
            )
            entry.save(update_fields=['savings_entry'])

            savings_account.value -= amount
            savings_account.save()

    def unit_cost_for(self, value: Money) -> Money:
        """Unit cost that makes the capital exactly `value` with the current shares. The
        unit cost is stored to the cent, so not every value can be reached."""
        if value.currency != self.unit_cost.currency:
            raise ValueError(f'Value must be in {self.unit_cost.currency}')
        unit_cost = (value.amount / self.shares).quantize(Decimal('0.01'))
        if unit_cost * self.shares != value.amount:
            raise ValueError(f'With {self.shares} shares the value must be a multiple of '
                             f'{Money(self.shares * Decimal("0.01"), value.currency)}')
        return Money(unit_cost, value.currency)

    def revalue(self, new_capital: Money, timestamp, reason):
        """Record a gain or loss in value with no cash moving: the unit cost changes,
        the shares stay the same."""
        if not self.is_active:
            raise ValueError(f'{self.name} has been liquidated')
        if new_capital.amount <= 0:
            raise ValueError('A business worth nothing should be liquidated')
        unit_cost = self.unit_cost_for(new_capital)
        change = new_capital - self.capital()
        if not change.amount:
            raise ValueError('The value is unchanged')

        with db_transaction.atomic():
            self.unit_cost = unit_cost
            self.save()
            BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=abs(change),
                description=f'Revaluation: {reason}',
                timestamp=timestamp,
                transaction_type='CR' if change.amount > 0 else 'DR',
                kind=BusinessTransaction.REVALUE,
            )
        return change

    def ledger(self):
        """The business's entries, oldest first, each with its effect on capital and the
        capital after it. Liquidation takes capital to zero (its amount is the payout,
        including profit or loss); a profit distribution leaves capital alone."""
        rows, capital = [], Money(0, self.unit_cost.currency)
        for entry in self.business_transactions.select_related('reversed_by').order_by('timestamp', 'pk'):
            if entry.kind == BusinessTransaction.LIQUIDATE:
                change = -capital
            elif entry.kind == BusinessTransaction.DIVIDEND:
                change = Money(0, capital.currency)
            elif entry.transaction_type == 'CR':
                change = entry.amount
            else:
                change = -entry.amount
            capital += change
            rows.append({'entry': entry, 'change': change, 'capital': capital})
        return rows

    def periods(self):
        """This row's financial years, oldest first. A plow back closes a year and the
        same row carries on into the next; a liquidation closes the last one."""
        ledger = self.ledger()
        currency = self.unit_cost.currency
        plow_backs = sum(1 for row in ledger
                         if row['entry'].kind == BusinessTransaction.PLOWBACK and not row['entry'].is_reversal_pair)
        period = BusinessPeriod(self, shift_years(self.date, -plow_backs), Money(0, currency))
        periods, capital = [], Money(0, currency)
        local = timezone.get_default_timezone()

        for row in ledger:
            if period is None:
                break
            entry, kind = row['entry'], row['entry'].kind
            capital = row['capital']
            if entry.is_reversal_pair:      # an entry and its reversal cancel out
                continue
            if kind == BusinessTransaction.FUND:
                period.funded += entry.amount
            elif kind == BusinessTransaction.INJECT:
                period.added += entry.amount
            elif kind == BusinessTransaction.WITHDRAW:
                period.withdrawn += entry.amount
            elif kind == BusinessTransaction.REVALUE:
                period.revaluation += row['change']
            elif kind == BusinessTransaction.DIVIDEND:
                period.paid_out += entry.amount
            elif kind == BusinessTransaction.PLOWBACK:
                period.kept += entry.amount
            elif kind == BusinessTransaction.LIQUIDATE:
                period.exit_gain += entry.amount + row['change']   # payout - capital before it

            if kind in (BusinessTransaction.PLOWBACK, BusinessTransaction.LIQUIDATE):
                period.end = entry.timestamp.astimezone(local).date()
                period.closing = capital
                period.liquidated = kind == BusinessTransaction.LIQUIDATE
                periods.append(period)
                period = (BusinessPeriod(self, shift_years(period.start, 1), capital)
                          if kind == BusinessTransaction.PLOWBACK else None)

        if period is not None:
            period.closing = capital
            periods.append(period)
        return periods

    def reversible_entry(self):
        """The entry "Reverse last entry" would undo: the latest one that isn't part of a
        reversal pair, if it's a kind that can be undone. Everything after it cancels out,
        so nothing depends on it."""
        if not self.is_active:
            return None
        latest = (self.business_transactions
                  .filter(reverses__isnull=True, reversed_by__isnull=True)
                  .order_by('-timestamp', '-pk').first())
        return latest if latest and latest.kind in BusinessTransaction.REVERSIBLE else None

    def reverse_entry(self, entry, timestamp, reason, savings_account=None):
        """Undo `entry` with an equal and opposite one, putting back what it changed.
        Entries that moved cash use the savings account they used (or, for older entries
        without that link, `savings_account`). Returns the reversal entry."""
        if entry.business_id != self.pk or entry != self.reversible_entry():
            raise ValueError('Only the latest entry of an active business can be reversed')
        if timestamp < entry.timestamp:
            raise ValueError(f'The reversal cannot be dated before the entry ({entry.timestamp:%Y-%m-%d %H:%M})')
        amount, kind = entry.amount, entry.kind

        if kind in BusinessTransaction.MOVES_CASH:
            if entry.savings_entry_id:
                savings_account = entry.savings_entry.savings
            if savings_account is None:
                raise ValueError('Choose the savings account the entry used')
            if savings_account.owner_id != self.owner_id or savings_account.value.currency != amount.currency:
                raise ValueError(f'Use one of your own {amount.currency} savings accounts')
            # Money that came out of savings goes back; money that went in comes out
            savings_out = kind in (BusinessTransaction.WITHDRAW, BusinessTransaction.DIVIDEND)
            if savings_out and savings_account.value < amount:
                raise ValueError(f'Insufficient funds: {savings_account} has {savings_account.value}')

        description = f'Reversal of: {entry.description} ({reason})'
        with db_transaction.atomic():
            if kind == BusinessTransaction.WITHDRAW:
                self.shares += self.shares_for(amount)
            elif kind == BusinessTransaction.INJECT:
                self.shares -= self.shares_for(amount)
            elif kind == BusinessTransaction.REVALUE:
                change = amount if entry.transaction_type == 'CR' else -amount
                self.unit_cost = self.unit_cost_for(self.capital() - change)
            elif kind == BusinessTransaction.PLOWBACK:
                self.unit_cost = self.unit_cost_for(self.capital() - amount)
                self.date = shift_years(self.date, -1)
            self.save()

            reversal = BusinessTransaction.objects.create(
                user=self.owner,
                business=self,
                amount=amount,
                description=description,
                timestamp=timestamp,
                transaction_type='CR' if entry.transaction_type == 'DR' else 'DR',
                kind=kind,
                reverses=entry,
            )
            if kind in BusinessTransaction.MOVES_CASH:
                reversal.savings_entry = SavingsTransaction.objects.create(
                    user=self.owner,
                    savings=savings_account,
                    amount=amount,
                    description=description,
                    timestamp=timestamp,
                    transaction_type='DR' if savings_out else 'CR',
                )
                reversal.save(update_fields=['savings_entry'])
                savings_account.value += -amount if savings_out else amount
                savings_account.save()
        return reversal

    def year_chain(self):
        """Every row of this business, first year to last, following the re-capitalization links."""
        first = self
        while first.previous_id:
            first = first.previous
        chain = [first]
        while hasattr(chain[-1], 'next_year'):
            chain.append(chain[-1].next_year)
        return chain

    def history(self):
        """All financial years of this business, across re-capitalized rows."""
        return [period for business in self.year_chain() for period in business.periods()]

    def liquidation_entry(self):
        return self.business_transactions.filter(kind=BusinessTransaction.LIQUIDATE).order_by('timestamp').first()

    def next_year_start(self):
        """Start date of the next financial year: one year on, or 28 Feb for a 29 Feb start."""
        try:
            return self.date.replace(year=self.date.year + 1)
        except ValueError:
            return self.date.replace(year=self.date.year + 1, day=28)

    def year_is_over(self):
        """An open business whose current financial year has run its course: its profit is
        due to be plowed back, paid out, or the business liquidated."""
        return self.is_active and timezone.localdate() >= self.next_year_start()

    def recapitalize_refusal(self):
        """Why this business can't be re-capitalized, or None if it can."""
        if hasattr(self, 'next_year'):
            return f'{self.name} of {self.date} has already been re-capitalized.'
        # A Liquidation entry (not is_active) is the test, so businesses liquidated before
        # liquidation closed them can still move on to the next year
        if not self.business_transactions.filter(kind=BusinessTransaction.LIQUIDATE).exists():
            return f'Liquidate {self.name} before re-capitalizing it for the next year.'
        return None

    def re_capitalize(self, savings, capital: Money, start_date):
        """Fund the next financial year of a liquidated business from savings: a new
        Business row linked back to this one. Returns the new business."""
        refusal = self.recapitalize_refusal()
        if refusal:
            raise ValueError(refusal)
        shares = self.shares_for(capital)
        if savings.owner_id != self.owner_id or savings.value.currency != capital.currency:
            raise ValueError(f'Fund it from one of your own {capital.currency} savings accounts')
        if savings.value < capital:
            raise ValueError(f'Insufficient funds in {savings}')

        timestamp = timezone.make_aware(datetime.combine(start_date, time()))
        with db_transaction.atomic():
            new_business = Business.objects.create(
                owner=self.owner,
                name=self.name,
                date=start_date,
                shares=shares,
                unit_cost=self.unit_cost,
                host_country=self.host_country,
                description=self.description,
                previous=self,
            )

            BusinessTransaction.objects.create(
                user=self.owner,
                business=new_business,
                amount=capital,
                description=f'Recapitalization of {self.name}',
                timestamp=timestamp,
                transaction_type='CR',
                kind=BusinessTransaction.FUND,
            )

            SavingsTransaction.objects.create(
                user=self.owner,
                savings=savings,
                amount=capital,
                description=f'Recapitalization of {self.name}',
                timestamp=timestamp,
                transaction_type='DR'
            )

            savings.value -= capital
            savings.save()

            if self.is_active:
                self.is_active = False
                self.save()

        return new_business

def shift_months(day, months):
    """`day` moved by whole months, kept inside a shorter month (31 Jan + 1 month is 28/29 Feb)."""
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


def start_of_day(day):
    """Midnight local time on `day`, for ledger entries dated by a date alone."""
    return timezone.make_aware(datetime.combine(day, time()))


# A fixed asset's tenancy
class Rent(models.Model):
    """The tenancy of a fixed asset: `amount` (in the asset's currency) every `duration`
    months or years, from `date`. `paid_until` is the end of the last period paid for,
    which is when the next rent falls due."""
    MONTH, YEAR = 'M', 'Y'
    PERIOD_CHOICES = [(MONTH, 'Months'), (YEAR, 'Years')]
    DUE_SOON_DAYS = 30

    amount = models.DecimalField(max_digits=12, decimal_places=2)
    date = models.DateField()
    duration = models.IntegerField(default=1)
    period = models.CharField(max_length=5, choices=PERIOD_CHOICES)
    is_active = models.BooleanField(default=True)
    paid_until = models.DateField(null=True, blank=True)

    def months(self) -> int:
        return self.duration * (12 if self.period == self.YEAR else 1)

    def term(self) -> str:
        """E.g. "1 year", "6 months"."""
        unit = 'year' if self.period == self.YEAR else 'month'
        return f'{self.duration} {unit}{"" if self.duration == 1 else "s"}'

    def due_date(self) -> date:
        return self.paid_until or shift_months(self.date, self.months())

    def days_to_due(self) -> int:
        return (self.due_date() - timezone.localdate()).days

    def is_overdue(self) -> bool:
        return self.is_active and self.days_to_due() < 0

    def is_due_soon(self) -> bool:
        return self.is_active and 0 <= self.days_to_due() <= self.DUE_SOON_DAYS

    def annual_amount(self) -> Decimal:
        return (self.amount * 12 / self.months()).quantize(Decimal('0.01'))


def check_account(savings_account, owner_id, amount: Money, paying_out=False):
    """Cash for a fixed asset moves through one of the owner's savings accounts in the
    same currency; one paying out must have the funds."""
    if savings_account.owner_id != owner_id or savings_account.value.currency != amount.currency:
        raise ValueError(f'Use one of your own {amount.currency} savings accounts')
    if paying_out and savings_account.value < amount:
        raise ValueError(f'Insufficient funds: {savings_account.holder} has {savings_account.value}')


class FixedAsset(models.Model):
    """Property, land, vehicles, equipment. `value` is what it is worth now: the price
    paid, plus improvements, moved by revaluations. Once sold the asset is inactive and
    `value` stays at its value on the day it was sold."""
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=30)
    date = models.DateField(default=timezone.now)
    value = MoneyField(max_digits=12, decimal_places=2)
    host_country = models.CharField(max_length=2)
    description = models.CharField(max_length=250, default='', blank=True)
    rent = models.ForeignKey(Rent, on_delete=models.CASCADE, default=None, blank=True, null=True)
    is_active = models.BooleanField(default=True)
    growth_rate = models.FloatField(default=0)  # annual appreciation % for forecasting

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'FixedAsset'

    def update_holders(self):
        # get all holders in savings
        holders = FixedAsset.objects.filter(owner=self.owner).values_list('name', flat=True).distinct()
        self.owner.preference.fixed_asset_holders = list(holders)
        self.owner.preference.save()

    def to_usd(self):
        exchange_rate_qs = ExchangeRate.objects.all()
        value = self.value / exchange_rate_qs.get(target_currency=self.value_currency).rate
        return Money(value.amount, 'USD')

    # --- putting it on the books -------------------------------------------------

    @classmethod
    def acquire(cls, owner, name, value: Money, date, host_country, description='', growth_rate=0,
                savings_account=None):
        """Put a fixed asset on the books. Bought with `savings_account`, the price comes
        out of it; without one it is an asset already owned, and only its value is recorded."""
        if value.amount <= 0:
            raise ValueError('Value must be more than zero')
        if savings_account is not None:
            check_account(savings_account, owner.pk, value, paying_out=True)

        with db_transaction.atomic():
            asset = cls.objects.create(owner=owner, name=name, value=value, date=date,
                                       host_country=host_country, description=description,
                                       growth_rate=growth_rate)
            if savings_account is not None:
                asset._record(FixedAssetTransaction.PURCHASE, 'CR', value, start_of_day(date),
                              f'Bought with funds from {savings_account.holder}',
                              savings_account, 'DR', f'Purchase of {name}')
            else:
                asset._record(FixedAssetTransaction.PURCHASE, 'CR', value, start_of_day(date),
                              'Recorded as already owned')
        return asset

    def _record(self, kind, entry_type, amount, timestamp, description,
                savings_account=None, savings_type=None, savings_description=None, **extra):
        """Write a ledger entry. With a savings account the cash moves there too: 'DR'
        takes it out of the account, 'CR' pays it in."""
        entry = FixedAssetTransaction(user=self.owner, fixed_asset=self, amount=amount,
                                      description=description, timestamp=timestamp,
                                      transaction_type=entry_type, kind=kind, **extra)
        if savings_account is not None:
            entry.savings_entry = SavingsTransaction.objects.create(
                user=self.owner, savings=savings_account, amount=amount,
                description=savings_description or f'{description} ({self.name})',
                timestamp=timestamp, transaction_type=savings_type)
            if savings_type == 'DR':
                savings_account.value -= amount
            else:
                savings_account.value += amount
            savings_account.save()
        entry.save()
        return entry

    def _check_open(self, amount: Money = None, allow_zero=False):
        if not self.is_active:
            raise ValueError(f'{self.name} has been sold')
        if amount is not None:
            if amount.currency != self.value.currency:
                raise ValueError(f'Amount must be in {self.value.currency}')
            if amount.amount < 0 or (amount.amount == 0 and not allow_zero):
                raise ValueError('Amount must be more than zero')

    # --- value -------------------------------------------------------------------

    def improve(self, amount: Money, savings_account, timestamp, description=''):
        """Spend on the asset in a way that adds to its value (an extension, a new roof):
        the money comes out of savings and the value goes up by the same amount."""
        self._check_open(amount)
        check_account(savings_account, self.owner_id, amount, paying_out=True)
        note = f': {description}' if description else ''
        with db_transaction.atomic():
            self.value += amount
            self.save()
            return self._record(FixedAssetTransaction.IMPROVE, 'CR', amount, timestamp,
                                f'Improvement{note}', savings_account, 'DR')

    def revalue(self, new_value: Money, timestamp, reason):
        """Record a new valuation with no cash moving. Returns the change in value."""
        self._check_open(new_value)
        change = new_value - self.value
        if not change.amount:
            raise ValueError('The value is unchanged')
        with db_transaction.atomic():
            self.value = new_value
            self.save()
            self._record(FixedAssetTransaction.REVALUE, 'CR' if change.amount > 0 else 'DR',
                         abs(change), timestamp, f'Revaluation: {reason}')
        return change

    def sell(self, price: Money, savings_account, timestamp, description=''):
        """Sell or dispose of the asset. The price goes into savings (a disposal for nothing
        needs no account) and the asset comes off the books, ending any tenancy. Its value
        stays as it was, so the gain or loss is price - value. Returns the gain."""
        self._check_open(price, allow_zero=True)
        if price.amount:
            if savings_account is None:
                raise ValueError('Choose the savings account the money went into')
            check_account(savings_account, self.owner_id, price)
        else:
            savings_account = None
        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            self._record(FixedAssetTransaction.SALE, 'DR', price, timestamp, f'Sale of {self.name}{note}',
                         savings_account, 'CR')
            if self.rent is not None and self.rent.is_active:
                self.rent.is_active = False
                self.rent.save()
            self.is_active = False
            self.save()
        return price - self.value

    # --- income ------------------------------------------------------------------

    def add_expense(self, amount: Money, savings_account, timestamp, description):
        """A running cost (repairs, tax, insurance, agent's fee): paid from savings, the
        value is unchanged and it comes off the asset's income."""
        self._check_open(amount)
        check_account(savings_account, self.owner_id, amount, paying_out=True)
        return self._record(FixedAssetTransaction.EXPENSE, 'DR', amount, timestamp,
                            f'Expense: {description}', savings_account, 'DR')

    def start_tenancy(self, amount: Decimal, start, duration, period, savings_account=None, timestamp=None):
        """Let the asset out from `start`. With a savings account, the first period's rent
        was received into it; otherwise the first rent is due on `start`."""
        self._check_open()
        if self.rent is not None and self.rent.is_active:
            raise ValueError('End the current tenancy first')
        with db_transaction.atomic():
            self.rent = Rent.objects.create(amount=amount, date=start, duration=duration,
                                            period=period, paid_until=start)
            self.save()
            if savings_account is not None:
                self.collect_rent(savings_account, timestamp or start_of_day(start))
        return self.rent

    def collect_rent(self, savings_account, timestamp, amount: Money = None):
        """Receive the rent for the next unpaid period into savings; the next rent then falls
        due a term later. Returns the ledger entry."""
        rent = self.rent
        if rent is None or not rent.is_active:
            raise ValueError(f'{self.name} has no active tenancy')
        amount = Money(rent.amount, self.value.currency) if amount is None else amount
        self._check_open(amount)
        check_account(savings_account, self.owner_id, amount)

        start = rent.due_date()
        end = shift_months(start, rent.months())
        with db_transaction.atomic():
            entry = self._record(FixedAssetTransaction.RENT, 'CR', amount, timestamp,
                                 f'Rent for {start:%d %b %Y} to {end:%d %b %Y}', savings_account, 'CR',
                                 f'Rent from {self.name} for {start:%d %b %Y} to {end:%d %b %Y}',
                                 rent=rent, period_start=start)
            rent.paid_until = end
            rent.save()
        return entry

    def end_tenancy(self):
        if self.rent is None or not self.rent.is_active:
            raise ValueError(f'{self.name} has no active tenancy')
        self.rent.is_active = False
        self.rent.save()

    def resume_tenancy(self):
        self._check_open()
        if self.rent is None or self.rent.is_active:
            raise ValueError(f'{self.name} has no ended tenancy to resume')
        self.rent.is_active = True
        self.rent.save()

    # --- reading the ledger --------------------------------------------------------

    def ledger(self):
        """Entries oldest first, each with its effect on the value and the value after it.
        Rent and expenses leave the value alone; a sale takes it to zero."""
        rows, value = [], Money(0, self.value.currency)
        entries = self.fixed_asset_transactions.select_related('reversed_by').order_by('timestamp', 'pk')
        for entry in entries:
            if entry.kind in (FixedAssetTransaction.RENT, FixedAssetTransaction.EXPENSE):
                change = Money(0, value.currency)
            elif entry.kind == FixedAssetTransaction.SALE:
                change = -value
            else:
                change = entry.signed_amount()
            value += change
            rows.append({'entry': entry, 'change': change, 'value': value})
        return rows

    def _live_entries(self):
        """Entries still in effect: a reversed entry and its reversal cancel out."""
        return self.fixed_asset_transactions.filter(reverses__isnull=True, reversed_by__isnull=True)

    def cost(self) -> Money:
        """What has been paid for it: the purchase plus improvements."""
        total = Money(0, self.value.currency)
        for entry in self._live_entries().filter(kind__in=[FixedAssetTransaction.PURCHASE,
                                                           FixedAssetTransaction.IMPROVE]):
            total += entry.amount
        return total

    def income(self, year=None) -> dict:
        """Rent collected, expenses paid and the net, all time or in one calendar year."""
        zero = Money(0, self.value.currency)
        totals = {'rent': zero, 'expenses': zero}
        entries = self._live_entries().filter(kind__in=[FixedAssetTransaction.RENT, FixedAssetTransaction.EXPENSE])
        if year is not None:
            entries = entries.filter(timestamp__year=year)
        for entry in entries:
            key = 'rent' if entry.kind == FixedAssetTransaction.RENT else 'expenses'
            totals[key] += entry.amount
        totals['net'] = totals['rent'] - totals['expenses']
        return totals

    def sale_entry(self):
        return self.fixed_asset_transactions.filter(kind=FixedAssetTransaction.SALE).first()

    def gross_yield(self):
        """A year's rent as a % of the value, while it is let."""
        if self.rent is None or not self.rent.is_active or not self.value.amount:
            return None
        return (self.rent.annual_amount() / self.value.amount * 100).quantize(Decimal('0.1'))

    # --- undoing a mistake -------------------------------------------------------

    def reversible_entry(self):
        """The entry "Reverse" would undo: the latest one still in effect, if it is a kind
        that can be undone (not the purchase or the sale)."""
        if not self.is_active:
            return None
        latest = self._live_entries().order_by('-timestamp', '-pk').first()
        return latest if latest and latest.kind in FixedAssetTransaction.REVERSIBLE else None

    def reverse_entry(self, entry, timestamp, reason):
        """Undo `entry` with an equal and opposite one, putting back what it changed: the
        value, the savings account it used, and for rent, when the next rent is due.
        Returns the reversal entry."""
        if entry.fixed_asset_id != self.pk or entry != self.reversible_entry():
            raise ValueError('Only the latest entry of an asset you still own can be reversed')

        savings_account = savings_type = None
        if entry.kind in FixedAssetTransaction.MOVES_CASH:
            if entry.savings_entry_id is None:
                raise ValueError('The savings entry this used is gone, so it cannot be reversed here')
            savings_account = entry.savings_entry.savings
            savings_type = 'CR' if entry.savings_entry.transaction_type == 'DR' else 'DR'
            if savings_type == 'DR' and savings_account.value < entry.amount:
                raise ValueError(f'Insufficient funds: {savings_account.holder} has {savings_account.value}')

        with db_transaction.atomic():
            if entry.kind in (FixedAssetTransaction.IMPROVE, FixedAssetTransaction.REVALUE):
                self.value -= entry.signed_amount()
                self.save()
            if entry.kind == FixedAssetTransaction.RENT and entry.rent_id and entry.rent_id == self.rent_id:
                self.rent.paid_until = entry.period_start
                self.rent.save()
            return self._record(entry.kind, 'DR' if entry.transaction_type == 'CR' else 'CR', entry.amount,
                                timestamp, f'Reversal of "{entry.description}": {reason}',
                                savings_account, savings_type, reverses=entry)


class Liability(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    name = models.CharField(max_length=30)
    date = models.DateField(default=timezone.now)
    initial_amount = MoneyField(max_digits=12, decimal_places=2)
    balance_amount = MoneyField(max_digits=12, decimal_places=2)
    pay_method = models.CharField(max_length=30)
    interest = models.DecimalField(max_digits=5, decimal_places=2)
    host_country = models.CharField(max_length=2)

    def __str__(self):
        return self.name
    
    class Meta:
        verbose_name = 'Liability'

# Liability
class BorrowedFund(models.Model):
    """Money borrowed. `borrowed_amount` is the principal first received; `settlement_amount`
    is what is still owed (principal plus interest and charges, less repayments). Once
    nothing is owed the loan is settled (inactive)."""
    DUE_SOON_DAYS = 30

    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    source = models.CharField(max_length=50)
    host_country = models.CharField(max_length=2, default='NG')
    borrowed_amount = MoneyField(max_digits=12, decimal_places=2) # principal
    settlement_amount = MoneyField(max_digits=12, decimal_places=2) # still owed
    date = models.DateTimeField()
    savings_account = models.ForeignKey(Saving, on_delete=models.CASCADE)
    description = models.CharField(max_length=250, blank=True)
    terminal_date = models.DateTimeField()
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.source

    def to_usd(self):
        """What is still owed, in USD."""
        exchange_rate_qs = ExchangeRate.objects.all()
        value = self.settlement_amount / exchange_rate_qs.get(target_currency=self.settlement_amount_currency).rate
        return Money(value.amount, 'USD')

    # --- taking the loan ---------------------------------------------------------

    @classmethod
    def take(cls, owner, source, amount: Money, settlement_amount: Money, date, terminal_date, host_country,
             savings_account, description=''):
        """Borrow `amount` into `savings_account`, to be settled with `settlement_amount`
        (the difference is the interest agreed) by `terminal_date`."""
        if amount.amount <= 0:
            raise ValueError('Amount borrowed must be more than zero')
        if settlement_amount.currency != amount.currency:
            raise ValueError('The amount to repay must be in the same currency')
        if settlement_amount < amount:
            raise ValueError('The amount to repay cannot be less than the amount borrowed')
        if terminal_date < date:
            raise ValueError('The due date cannot be before the loan date')
        check_account(savings_account, owner.pk, amount)

        with db_transaction.atomic():
            loan = cls.objects.create(owner=owner, source=source, host_country=host_country,
                                      borrowed_amount=amount, settlement_amount=settlement_amount,
                                      date=date, terminal_date=terminal_date, savings_account=savings_account,
                                      description=description)
            loan._record(BorrowedFundTransaction.BORROW, 'DR', amount, date, f'Borrowed from {source}',
                         savings_account, 'CR', f'Borrowed from {source}')
            interest = settlement_amount - amount
            if interest.amount:
                loan._record(BorrowedFundTransaction.CHARGE, 'DR', interest, date, 'Interest agreed at the start')
        return loan

    def _record(self, kind, entry_type, amount, timestamp, description,
                savings_account=None, savings_type=None, savings_description=None, **extra):
        """Write a ledger entry. DR adds to what is owed, CR takes from it. With a savings
        account the cash moves there too: 'CR' pays it in, 'DR' takes it out."""
        entry = BorrowedFundTransaction(user=self.owner, borrowed_fund=self, amount=amount,
                                        description=description, timestamp=timestamp,
                                        transaction_type=entry_type, kind=kind, **extra)
        if savings_account is not None:
            entry.savings_entry = SavingsTransaction.objects.create(
                user=self.owner, savings=savings_account, amount=amount,
                description=savings_description or f'{description} ({self.source})',
                timestamp=timestamp, transaction_type=savings_type)
            if savings_type == 'DR':
                savings_account.value -= amount
            else:
                savings_account.value += amount
            savings_account.save()
        entry.save()
        return entry

    def _check(self, amount: Money, within_balance=False):
        if not self.is_active:
            raise ValueError(f'The loan from {self.source} is settled')
        if amount.currency != self.settlement_amount.currency:
            raise ValueError(f'Amount must be in {self.settlement_amount.currency}')
        if amount.amount <= 0:
            raise ValueError('Amount must be more than zero')
        if within_balance and amount > self.settlement_amount:
            raise ValueError(f'Only {self.settlement_amount} is owed')

    def _settle_if_paid(self):
        self.is_active = self.settlement_amount.amount > 0
        self.save()

    # --- changes -----------------------------------------------------------------

    def repay(self, amount: Money, savings_account, timestamp, description=''):
        """Pay some or all of what is owed from savings. Paying it all settles the loan."""
        self._check(amount, within_balance=True)
        check_account(savings_account, self.owner_id, amount, paying_out=True)
        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            self.settlement_amount -= amount
            self._settle_if_paid()
            return self._record(BorrowedFundTransaction.REPAY, 'CR', amount, timestamp,
                                f'Repayment to {self.source}{note}', savings_account, 'DR')

    def borrow_more(self, amount: Money, savings_account, timestamp, description=''):
        """Borrow more on the same loan, into savings. Interest on it is a separate charge."""
        self._check(amount)
        check_account(savings_account, self.owner_id, amount)
        note = f' ({description})' if description else ''
        with db_transaction.atomic():
            self.settlement_amount += amount
            self.save()
            return self._record(BorrowedFundTransaction.TOPUP, 'DR', amount, timestamp,
                                f'Further borrowing from {self.source}{note}', savings_account, 'CR')

    def add_charge(self, amount: Money, timestamp, reason):
        """Interest, a penalty or a fee added to what is owed. No cash moves."""
        self._check(amount)
        with db_transaction.atomic():
            self.settlement_amount += amount
            self.save()
            return self._record(BorrowedFundTransaction.CHARGE, 'DR', amount, timestamp, f'Charge: {reason}')

    def forgive(self, amount: Money, timestamp, reason):
        """The lender lets some or all of it go. No cash moves; forgiving it all settles the loan."""
        self._check(amount, within_balance=True)
        with db_transaction.atomic():
            self.settlement_amount -= amount
            self._settle_if_paid()
            return self._record(BorrowedFundTransaction.FORGIVE, 'CR', amount, timestamp, f'Forgiven: {reason}')

    # --- reading -----------------------------------------------------------------

    def ledger(self):
        """Entries oldest first, each with what was owed after it."""
        rows, owed = [], Money(0, self.settlement_amount.currency)
        for entry in self.borrowed_fund_transactions.select_related('reversed_by').order_by('timestamp', 'pk'):
            owed += entry.signed_amount()
            rows.append({'entry': entry, 'owed': owed})
        return rows

    def _live_entries(self):
        """Entries still in effect: a reversed entry and its reversal cancel out."""
        return self.borrowed_fund_transactions.filter(reverses__isnull=True, reversed_by__isnull=True)

    def totals(self) -> dict:
        """Borrowed (first and further), repaid, interest and charges, and forgiven."""
        zero = Money(0, self.settlement_amount.currency)
        keys = {BorrowedFundTransaction.BORROW: 'borrowed', BorrowedFundTransaction.TOPUP: 'borrowed',
                BorrowedFundTransaction.REPAY: 'repaid', BorrowedFundTransaction.CHARGE: 'charges',
                BorrowedFundTransaction.FORGIVE: 'forgiven'}
        totals = dict.fromkeys(set(keys.values()), zero)
        for entry in self._live_entries():
            totals[keys[entry.kind]] += entry.amount
        return totals

    def repaid_pct(self):
        """Share of everything owed so far that has been repaid or forgiven."""
        totals = self.totals()
        cleared = totals['repaid'] + totals['forgiven']
        whole = cleared + self.settlement_amount
        if not whole.amount:
            return None
        return int(cleared.amount / whole.amount * 100)

    def days_to_due(self) -> int:
        return (timezone.localtime(self.terminal_date).date() - timezone.localdate()).days

    def is_overdue(self) -> bool:
        return self.is_active and self.days_to_due() < 0

    def is_due_soon(self) -> bool:
        return self.is_active and 0 <= self.days_to_due() <= self.DUE_SOON_DAYS

    def settled_on(self):
        """When the last payment or write-off cleared it, for a settled loan."""
        if self.is_active:
            return None
        last = self._live_entries().order_by('-timestamp', '-pk').first()
        return last.timestamp if last else None

    # --- undoing a mistake -------------------------------------------------------

    def reversible_entry(self):
        """The entry "Reverse" would undo: the latest still in effect, unless it is the
        original borrowing. Works on a settled loan too, to undo the payment that settled it."""
        latest = self._live_entries().order_by('-timestamp', '-pk').first()
        return latest if latest and latest.kind in BorrowedFundTransaction.REVERSIBLE else None

    def reverse_entry(self, entry, timestamp, reason):
        """Undo `entry` with an equal and opposite one, putting back what is owed and the
        savings account it used. Returns the reversal entry."""
        if entry.borrowed_fund_id != self.pk or entry != self.reversible_entry():
            raise ValueError('Only the latest entry can be reversed, and not the original borrowing')

        savings_account = savings_type = None
        if entry.kind in BorrowedFundTransaction.MOVES_CASH:
            if entry.savings_entry_id is None:
                raise ValueError('The savings entry this used is gone, so it cannot be reversed here')
            savings_account = entry.savings_entry.savings
            savings_type = 'CR' if entry.savings_entry.transaction_type == 'DR' else 'DR'
            if savings_type == 'DR' and savings_account.value < entry.amount:
                raise ValueError(f'Insufficient funds: {savings_account.holder} has {savings_account.value}')
        if self.settlement_amount - entry.signed_amount() < Money(0, self.settlement_amount.currency):
            raise ValueError('Reversing it would leave less than nothing owed')

        with db_transaction.atomic():
            self.settlement_amount -= entry.signed_amount()
            self._settle_if_paid()
            return self._record(entry.kind, 'CR' if entry.transaction_type == 'DR' else 'DR', entry.amount,
                                timestamp, f'Reversal of "{entry.description}": {reason}',
                                savings_account, savings_type, reverses=entry)


# Fund pulled out from savings account
class RewardFund(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    date = models.DateTimeField(default=timezone.now)
    amount = MoneyField(max_digits=12, decimal_places=2)
    savings_account = models.ForeignKey(Saving, on_delete=models.CASCADE)
    description = models.CharField(max_length=250, blank=True)

    def __str__(self):
        return f"Reward {self.owner.username}: {self.amount}"
    
    def savings_transaction(self):
        
        SavingsTransaction.objects.create(
            user=self.owner,
            savings=self.savings_account,
            amount=self.amount,
            description=self.description,
            timestamp=self.date,
            transaction_type='DR'
        )
        self.savings_account.value -= self.amount
        self.savings_account.save()

# Fund injected into savings account
class InjectFund(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE)
    date = models.DateTimeField(default=timezone.now)
    amount = MoneyField(max_digits=12, decimal_places=2)
    savings_account = models.ForeignKey(Saving, on_delete=models.CASCADE)
    description = models.CharField(max_length=250, blank=True)

    def __str__(self):
        return f"Inject {self.owner.username}: {self.amount}"
    
    def savings_transaction(self):
        
        SavingsTransaction.objects.create(
            user=self.owner,
            savings=self.savings_account,
            amount=self.amount,
            description=self.description,
            timestamp=self.date,
            transaction_type='CR'
        )
        self.savings_account.value += self.amount
        self.savings_account.save()
        

# transactions
class BusinessTransaction(models.Model):
    # What the entry was, so reports don't have to guess from DR/CR
    FUND, INJECT, WITHDRAW, REVALUE = 'FUND', 'INJECT', 'WITHDRAW', 'REVALUE'
    PLOWBACK, DIVIDEND, LIQUIDATE = 'PLOWBACK', 'DIVIDEND', 'LIQUIDATE'
    KIND_CHOICES = [
        (FUND, 'Funding'),
        (INJECT, 'Capital injection'),
        (WITHDRAW, 'Capital withdrawal'),
        (REVALUE, 'Revaluation'),
        (PLOWBACK, 'Plow back'),
        (DIVIDEND, 'Profit distribution'),
        (LIQUIDATE, 'Liquidation'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_business_transactions")
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name='business_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # The savings entry on the other side, for entries that move cash (set from #39 on)
    savings_entry = models.OneToOneField('SavingsTransaction', null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name='business_entry')
    # Set on a reversal: the entry it undoes (each entry can be reversed once)
    reverses = models.OneToOneField('self', null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='reversed_by')

    # Kinds that "Reverse last entry" can undo, and those that also move cash
    REVERSIBLE = (WITHDRAW, INJECT, REVALUE, PLOWBACK, DIVIDEND)
    MOVES_CASH = (WITHDRAW, INJECT, DIVIDEND)

    @property
    def is_reversal_pair(self):
        """A reversal, or an entry that has been reversed: together they cancel out."""
        return self.reverses_id is not None or hasattr(self, 'reversed_by')

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"
    
class FixedAssetTransaction(models.Model):
    # What the entry was. CR adds to the asset's value, DR takes from it, except rent and
    # expenses (income, the value is unchanged) and a sale (the amount is the price).
    PURCHASE, IMPROVE, REVALUE = 'PURCHASE', 'IMPROVE', 'REVALUE'
    RENT, EXPENSE, SALE = 'RENT', 'EXPENSE', 'SALE'
    KIND_CHOICES = [
        (PURCHASE, 'Purchase'),
        (IMPROVE, 'Improvement'),
        (REVALUE, 'Revaluation'),
        (RENT, 'Rent'),
        (EXPENSE, 'Expense'),
        (SALE, 'Sale'),
    ]
    # Kinds that "Reverse" can undo, and those that moved cash through savings
    REVERSIBLE = (IMPROVE, REVALUE, RENT, EXPENSE)
    MOVES_CASH = (IMPROVE, RENT, EXPENSE)

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_fixed_asset_transactions")
    fixed_asset = models.ForeignKey(FixedAsset, on_delete=models.CASCADE, related_name='fixed_asset_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # The savings entry on the other side, for entries that move cash
    savings_entry = models.OneToOneField('SavingsTransaction', null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name='fixed_asset_entry')
    # Set on a reversal: the entry it undoes (each entry can be reversed once)
    reverses = models.OneToOneField('self', null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='reversed_by')
    # For rent: the tenancy and the start of the period it paid for
    rent = models.ForeignKey(Rent, null=True, blank=True, on_delete=models.SET_NULL, related_name='payments')
    period_start = models.DateField(null=True, blank=True)

    def signed_amount(self) -> Money:
        return self.amount if self.transaction_type == 'CR' else -self.amount

    @property
    def is_reversal_pair(self):
        """A reversal, or an entry that has been reversed: together they cancel out."""
        return self.reverses_id is not None or hasattr(self, 'reversed_by')

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"

class LiabilityTransaction(models.Model):

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_liability_transactions")
    liability = models.ForeignKey(Liability, on_delete=models.CASCADE, related_name='liability_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"

class InvestmentTransaction(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_investment_transactions")
    investment = models.ForeignKey(Investment, on_delete=models.CASCADE, related_name='investment_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"

class StockTransaction(models.Model):
    # What the entry was. A buy is CR (amount paid), a sale DR (amount received), a price
    # change CR/DR by the change in value, a dividend CR (paid into savings).
    BUY, SELL, PRICE, DIVIDEND = 'BUY', 'SELL', 'PRICE', 'DIVIDEND'
    KIND_CHOICES = [(BUY, 'Purchase'), (SELL, 'Sale'), (PRICE, 'Price update'), (DIVIDEND, 'Dividend')]
    REVERSIBLE = (BUY, SELL, PRICE, DIVIDEND)    # except a holding's first purchase
    MOVES_CASH = (BUY, SELL, DIVIDEND)

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_stock_transactions")
    stock = models.ForeignKey(Stock, on_delete=models.CASCADE, related_name='stock_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # Units bought or sold; the price set by a buy or price update; and what the holding's
    # average cost and price were before, so the entry can be reversed
    units = models.PositiveIntegerField(null=True, blank=True)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    prior_unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    prior_unit_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    savings_entry = models.OneToOneField('SavingsTransaction', null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name='stock_entry')
    reverses = models.OneToOneField('self', null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='reversed_by')

    def realised_gain(self) -> Money:
        """For a sale: what it brought in less what the units sold had cost."""
        if self.kind != self.SELL or not self.units or self.prior_unit_cost is None:
            return Money(0, self.amount.currency)
        return self.amount - Money(self.prior_unit_cost * self.units, self.amount.currency)

    @property
    def is_reversal_pair(self):
        return self.reverses_id is not None or hasattr(self, 'reversed_by')

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"

class SavingsTransaction(models.Model):

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_savings_transactions")
    savings = models.ForeignKey(Saving, on_delete=models.CASCADE, related_name='savings_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"
 
class BorrowedFundTransaction(models.Model):
    # What the entry was. DR adds to what is owed, CR takes from it.
    BORROW, TOPUP, REPAY, CHARGE, FORGIVE = 'BORROW', 'TOPUP', 'REPAY', 'CHARGE', 'FORGIVE'
    KIND_CHOICES = [
        (BORROW, 'Borrowed'),
        (TOPUP, 'Further borrowing'),
        (REPAY, 'Repayment'),
        (CHARGE, 'Interest / charge'),
        (FORGIVE, 'Forgiven'),
    ]
    # Kinds that "Reverse" can undo, and those that moved cash through savings
    REVERSIBLE = (TOPUP, REPAY, CHARGE, FORGIVE)
    MOVES_CASH = (BORROW, TOPUP, REPAY)

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_borrowed_fund_transactions")
    borrowed_fund = models.ForeignKey(BorrowedFund, on_delete=models.CASCADE, related_name='borrowed_fund_transactions')
    amount = MoneyField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    transaction_type = models.CharField(max_length=2) # DR or CR
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # The savings entry on the other side, for entries that move cash
    savings_entry = models.OneToOneField('SavingsTransaction', null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name='borrowed_fund_entry')
    # Set on a reversal: the entry it undoes (each entry can be reversed once)
    reverses = models.OneToOneField('self', null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='reversed_by')

    def signed_amount(self) -> Money:
        """Effect on what is owed."""
        return self.amount if self.transaction_type == 'DR' else -self.amount

    @property
    def is_reversal_pair(self):
        return self.reverses_id is not None or hasattr(self, 'reversed_by')

    def __str__(self):
        return f"{self.user.username}:{self.amount}>>{self.transaction_type}"

class FinancialData(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE, default=1)
    date = models.DateTimeField(auto_now_add=True)
    worth = MoneyField(max_digits=12, decimal_places=2)
    savings = MoneyField(max_digits=12, decimal_places=2)
    investment = MoneyField(max_digits=12, decimal_places=2)
    stock = MoneyField(max_digits=12, decimal_places=2)
    business = MoneyField(max_digits=12, decimal_places=2)
    fixed_asset = MoneyField(max_digits=12, decimal_places=2)
    liability = MoneyField(max_digits=12, decimal_places=2)
    roi = MoneyField(max_digits=12, decimal_places=2)
    daily_roi = MoneyField(max_digits=12, decimal_places=2)
    present_roi = MoneyField(max_digits=12, decimal_places=2)
    networth_by_country = models.JSONField(null=True) 
    exchange_rate = models.JSONField(null=True)
    
    def __str__(self):
        return f'{self.date}: {self.worth}'
    
    def spread(self):

        return {
            'savings': format_percent(self.savings/self.worth),
            'investment': format_percent(self.investment/self.worth),
            'stock': format_percent(self.stock/self.worth),
            'business': format_percent(self.business/self.worth),
            'fixed_asset': format_percent(self.fixed_asset/self.worth)
        }
    
    def __networth(self):
        # worth is already stored as net worth (total assets − liabilities);
        # returning it directly avoids double-subtracting liabilities.
        return self.worth
    
    def save(self, *args, **kwargs):
        exchanges = ExchangeRate.objects.exclude(target_currency='USD').values_list('target_currency', 'rate')
        result = dict()
        for exchange in exchanges:
            result[exchange[0]] = exchange[1]
        self.exchange_rate = result
        super().save(*args, **kwargs)


class InfoNoteQuerySet(models.QuerySet):
    def without_files(self):
        """Lists never need the attachment bytes."""
        return self.defer('attachment_data')

    def open(self):
        return self.filter(status__in=['pending', 'in_progress'])

    def by_urgency(self):
        """High priority first, then medium, then low; oldest first within each."""
        rank = models.Case(models.When(priority='high', then=0), models.When(priority='medium', then=1),
                           default=2, output_field=models.IntegerField())
        return self.annotate(priority_rank=rank).order_by('priority_rank', 'created_at')


class InfoNote(models.Model):
    STALE_DAYS = 14
    PRIORITY_CHOICES = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High')]
    CATEGORY_CHOICES = [
        ('investment', 'Investment'), ('savings', 'Savings'),
        ('planning', 'Planning'), ('review', 'Review'), ('other', 'Other'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Pending'), ('in_progress', 'In Progress'), ('resolved', 'Resolved'),
    ]
    PRIORITY_BADGE = {'low': 'secondary', 'medium': 'warning', 'high': 'danger'}

    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='info_notes')
    title = models.CharField(max_length=200)
    content = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default='medium')
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='other')
    attachment = models.FileField(upload_to='infodesk/', null=True, blank=True)  # unused: no file storage
    # The attachment is kept in the database (Heroku's disk does not keep files)
    attachment_name = models.CharField(max_length=200, blank=True)
    attachment_type = models.CharField(max_length=50, blank=True)
    attachment_data = models.BinaryField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)

    objects = InfoNoteQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.title

    @property
    def has_attachment(self):
        return bool(self.attachment_name)

    @property
    def is_open(self):
        return self.status != 'resolved'

    @property
    def is_stale(self):
        return self.is_open and self.days_open > self.STALE_DAYS

    @property
    def priority_badge(self):
        return self.PRIORITY_BADGE.get(self.priority, 'secondary')

    @property
    def days_open(self):
        end = self.resolved_at if (self.status == 'resolved' and self.resolved_at) else timezone.now()
        return (end - self.created_at).days

    @property
    def age_display(self):
        days = self.days_open
        if days == 0:
            return 'today'
        if days < 7:
            return f'{days}d'
        if days < 30:
            return f'{days // 7}w'
        return f'{days // 30}mo'



# --- Risk score parameters (see networth/risk.py and the Risk Score study page) ---
# All stress values are the fraction of USD value lost in a 1-in-20 bad year (0-1).

class RiskParameter(models.Model):
    source = models.CharField(max_length=250, blank=True)
    reviewed_on = models.DateField(default=date.today)

    class Meta:
        abstract = True

    @property
    def is_stale(self):
        return (date.today() - self.reviewed_on).days > 180


class CountryRisk(RiskParameter):
    WORLD = 'WORLD'

    code = models.CharField(max_length=5, unique=True, help_text="ISO country code, or WORLD for the global factor")
    sovereign = models.FloatField(default=0, help_text="Sovereign/political stress loss (0-1)")
    convertibility = models.FloatField(default=0, help_text="Stress loss from funds that can't be moved or converted out (0-1)")
    at_war = models.BooleanField(default=False, help_text="War or total collapse: forces this layer to 1.0")

    class Meta:
        ordering = ['code']
        verbose_name_plural = 'country risks'

    def __str__(self):
        return self.code

    def stress(self):
        if self.at_war:
            return 1.0
        return 1 - (1 - self.sovereign) * (1 - self.convertibility)


class CurrencyRisk(RiskParameter):
    currency = models.CharField(max_length=3, unique=True)
    stress_floor = models.FloatField(default=0, help_text="Minimum 1-year stress loss vs USD from long-run history (0-1)")

    class Meta:
        ordering = ['currency']
        verbose_name_plural = 'currency risks'

    def __str__(self):
        return self.currency


class InstitutionRisk(RiskParameter):
    name = models.CharField(max_length=50, unique=True)
    aliases = models.CharField(max_length=250, blank=True, help_text="Other holder names for this institution, comma separated")
    failure_probability = models.FloatField(help_text="Chance of failure in a bad year (0-1)")
    loss_given_failure = models.FloatField(help_text="Share of uninsured value lost if it fails (0-1)")
    insured_limit = MoneyField(max_digits=14, decimal_places=2, default_currency='CAD', null=True, blank=True,
                               help_text="Deposit insurance cover per depositor; blank if none")

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'institution risks'

    def __str__(self):
        return self.name

    def names(self):
        return {self.name.lower()} | {a.strip().lower() for a in self.aliases.split(',') if a.strip()}


class AssetTypeRisk(RiskParameter):
    ASSET_CLASSES = [
        ('saving', 'Saving'), ('investment', 'Investment'), ('stock', 'Stock'),
        ('business', 'Business'), ('fixed_asset', 'Fixed Asset'),
    ]

    asset_class = models.CharField(max_length=20, choices=ASSET_CLASSES)
    category = models.CharField(max_length=30, blank=True, help_text="Blank = default for the asset class")
    stress = models.FloatField(help_text="Bad-year loss of the instrument itself (0-1)")

    class Meta:
        ordering = ['asset_class', 'category']
        unique_together = ('asset_class', 'category')
        verbose_name_plural = 'asset type risks'

    def __str__(self):
        return f'{self.asset_class}: {self.category or "default"}'
