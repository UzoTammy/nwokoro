"""Per-user asset locations (networth/locations.py and the Preferences page)."""
import datetime
import warnings
from decimal import Decimal
from importlib import import_module

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from djmoney.money import Money

from account.models import Preference
from .locations import add_location, location_choices, location_usage, remove_location
from .models import (BorrowedFund, BorrowedFundTransaction, Business, BusinessTransaction, ExchangeRate, FinancialData, FixedAsset, FixedAssetTransaction, InfoNote, InjectFund, Investment, InvestmentTransaction, Rent, RewardFund, Saving,
                     SavingsTransaction, Stock, StockTransaction, shift_months)
from .tools import AggregatedAsset, get_assets_liabilities, networth_by_currency

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def make_user(email='owner@example.com'):
    return get_user_model().objects.create_superuser(
        email=email, username=email.split('@')[0], date_of_birth=datetime.date(1980, 1, 1),
        password='a-strong-test-password')


def seed_exchange_rates():
    # Saving a record triggers a net-worth recalculation, which needs USD-based rates
    for currency, rate in (('USD', 1), ('CAD', 1.4), ('NGN', 1500)):
        ExchangeRate.objects.create(base_currency='USD', target_currency=currency, rate=rate)


def codes(user):
    return [loc['code'] for loc in Preference.objects.get_or_create(user=user)[0].locations]


class LocationHelpersTest(TestCase):

    def setUp(self):
        seed_exchange_rates()
        self.user = make_user()

    def test_new_user_starts_with_default_locations(self):
        self.assertEqual(codes(self.user), ['CA', 'NG', 'US'])

    def test_add_location_normalises_code_and_sorts_by_name(self):
        self.assertIsNone(add_location(self.user, ' gh ', 'Ghana'))
        self.assertEqual(codes(self.user), ['CA', 'GH', 'NG', 'US'])

    def test_add_location_rejects_bad_code_missing_name_and_duplicates(self):
        self.assertIsNotNone(add_location(self.user, 'GHA', 'Ghana'))
        self.assertIsNotNone(add_location(self.user, 'G1', 'Ghana'))
        self.assertIsNotNone(add_location(self.user, 'GH', '  '))
        self.assertIsNotNone(add_location(self.user, 'ng', 'Nigeria again'))
        self.assertEqual(codes(self.user), ['CA', 'NG', 'US'])

    def test_remove_location_but_never_the_last_one(self):
        self.assertIsNone(remove_location(self.user, 'US'))
        self.assertIsNone(remove_location(self.user, 'NG'))
        self.assertIsNotNone(remove_location(self.user, 'CA'))
        self.assertIsNotNone(remove_location(self.user, 'ZZ'))
        self.assertEqual(codes(self.user), ['CA'])

    def test_location_with_records_cannot_be_removed(self):
        add_location(self.user, 'GH', 'Ghana')
        saving = Saving.objects.create(owner=self.user, holder='Bank', host_country='GH',
                                       value=Money(100, 'USD'))
        self.assertEqual(location_usage(self.user)['GH'], 1)
        self.assertIn('1 record', remove_location(self.user, 'GH'))
        self.assertIn('GH', codes(self.user))

        saving.delete()
        self.assertIsNone(remove_location(self.user, 'GH'))
        self.assertNotIn('GH', codes(self.user))

    def test_choices_keep_a_removed_location_for_assets_already_in_it(self):
        remove_location(self.user, 'NG')
        self.assertNotIn('NG', [c for c, _ in location_choices(self.user)])
        self.assertIn('NG', [c for c, _ in location_choices(self.user, current='NG')])

    def test_lists_are_per_user(self):
        other = make_user('other@example.com')
        add_location(self.user, 'GH', 'Ghana')
        self.assertNotIn('GH', codes(other))


@override_settings(STORAGES=STATIC)
class LocationPagesTest(TestCase):

    def setUp(self):
        seed_exchange_rates()
        self.user = make_user()
        self.client.force_login(self.user)

    def test_preferences_page_adds_and_removes_locations(self):
        url = '/networth/preference/'
        self.client.post(url, {'location_action': 'add', 'code': 'GH', 'name': 'Ghana'})
        self.assertIn('GH', codes(self.user))
        self.assertContains(self.client.get(url), 'Ghana')

        self.client.post(url, {'location_action': 'remove', 'code': 'GH'})
        self.assertNotIn('GH', codes(self.user))

    def test_preferences_page_locks_locations_with_records(self):
        url = '/networth/preference/'
        Saving.objects.create(owner=self.user, holder='Bank', host_country='NG',
                              value=Money(100, 'NGN'))
        page = self.client.get(url).content.decode()
        self.assertIn('1 record', page)
        self.assertNotIn('name="code" value="NG"', page)   # no Remove button for NG
        self.assertIn('name="code" value="CA"', page)      # unused CA can be removed

        self.client.post(url, {'location_action': 'remove', 'code': 'NG'})
        self.assertIn('NG', codes(self.user))

    def test_asset_form_offers_the_users_locations(self):
        add_location(self.user, 'GH', 'Ghana')
        response = self.client.get('/networth/saving/create/')
        self.assertContains(response, 'Ghana (GH)')


class BusinessOwnershipTest(TestCase):
    """Business pages only ever find the signed-in user's business and savings accounts (#27)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.other = make_user('other@example.com')
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(10000, 'CAD'))
        self.other_saving = Saving.objects.create(owner=self.other, holder='Other Bank', host_country='CA',
                                                  value=Money(10000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10,
                                                unit_cost=Money(100, 'CAD'), host_country='CA')
        self.other_business = Business.objects.create(owner=self.other, name='Other Biz', shares=10,
                                                      unit_cost=Money(100, 'CAD'), host_country='CA')
        self.client.force_login(self.owner)

    def test_another_users_business_is_not_found(self):
        for name in ('networth-business-detail', 'networth-business-update',
                     'networth-business-liquidate', 'networth-business-re-capitalize'):
            with self.subTest(page=name):
                url = reverse(name, args=[self.other_business.pk])
                self.assertEqual(self.client.get(url).status_code, 404)
                if name != 'networth-business-detail':   # the detail page takes no POST
                    self.assertEqual(self.client.post(url, {}).status_code, 404)

    def test_owner_can_open_their_business(self):
        for name in ('networth-business-detail', 'networth-business-liquidate'):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[self.business.pk]))
                self.assertEqual(response.status_code, 200)

    def test_savings_dropdowns_offer_only_the_users_accounts(self):
        for name in ('networth-business-liquidate', 'networth-business-withdraw'):
            with self.subTest(page=name):
                form = self.client.get(reverse(name, args=[self.business.pk])).context['form']
                field = 'savings_account' if 'savings_account' in form.fields else 'savings'
                self.assertQuerySetEqual(form.fields[field].queryset, [self.saving])

    def test_cannot_liquidate_into_another_users_account(self):
        url = reverse('networth-business-liquidate', args=[self.business.pk])
        response = self.client.post(url, {'savings_account': self.other_saving.pk,
                                          'timestamp': '2026-12-01T10:00', 'return_type': 'P', 'value': '0'})
        self.assertEqual(response.status_code, 200)   # form re-shown with an error
        self.assertIn('savings_account', response.context['form'].errors)
        self.other_saving.refresh_from_db()
        self.assertEqual(self.other_saving.value, Money(10000, 'CAD'))

    def test_cannot_fund_a_business_from_another_users_account(self):
        url = reverse('networth-business-create', args=[self.other_saving.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {}).status_code, 404)


class BusinessLiquidationTest(TestCase):
    """Liquidating pays capital +/- profit or loss into savings and takes the business off the books (#28)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10,
                                                unit_cost=Money(100, 'CAD'), host_country='CA')
        self.url = reverse('networth-business-liquidate', args=[self.business.pk])
        self.client.force_login(self.owner)

    def liquidate(self, return_type='P', value='0'):
        return self.client.post(self.url, {'savings_account': self.saving.pk, 'timestamp': '2026-11-30T10:00',
                                           'return_type': return_type, 'value': value})

    def test_profit_is_paid_into_savings_and_business_is_closed(self):
        response = self.liquidate('P', '250')
        self.assertRedirects(response, reverse('business-list'))
        self.saving.refresh_from_db()
        self.business.refresh_from_db()
        self.assertEqual(self.saving.value, Money(6250, 'CAD'))     # 5000 + capital 1000 + profit 250
        self.assertFalse(self.business.is_active)
        self.assertNotIn(self.business, get_assets_liabilities(owner=self.owner)['business'])

    def test_loss_is_taken_off_the_capital(self):
        self.liquidate('L', '400')
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(5600, 'CAD'))     # 5000 + capital 1000 - loss 400

    def test_networth_unchanged_when_liquidated_at_cost(self):
        before = networth_by_currency('CAD', self.owner)
        self.liquidate('P', '')                                     # blank value means no profit
        self.assertEqual(networth_by_currency('CAD', self.owner), before)

    def test_both_ledger_entries_use_the_chosen_date(self):
        self.liquidate('P', '0')
        business_entry = BusinessTransaction.objects.get(business=self.business)
        savings_entry = SavingsTransaction.objects.filter(savings=self.saving).latest('pk')
        self.assertEqual(business_entry.timestamp, savings_entry.timestamp)
        self.assertEqual(business_entry.timestamp.date(), datetime.date(2026, 11, 30))

    def test_loss_larger_than_capital_is_rejected(self):
        response = self.liquidate('L', '1000.01')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)

    def test_cannot_liquidate_twice(self):
        self.liquidate('P', '0')
        detail = reverse('networth-business-detail', args=[self.business.pk])
        self.assertRedirects(self.liquidate('P', '0'), detail)
        self.assertRedirects(self.client.get(self.url), detail)
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(6000, 'CAD'))     # paid out once only


class BusinessUpdateTest(TestCase):
    """The update page edits a business's details but never its capital (#29)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10,
                                                unit_cost=Money(100, 'CAD'), host_country='CA',
                                                date=datetime.date(2024, 1, 15))
        self.url = reverse('networth-business-update', args=[self.business.pk])
        self.client.force_login(self.owner)

    def test_form_offers_details_only(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual(list(form.fields), ['name', 'description', 'host_country', 'date'])
        self.assertContains(response, 'value="2024-01-15"')   # date widget shows the current start date

    def test_saving_updates_details_and_leaves_capital_alone(self):
        response = self.client.post(self.url, {
            'name': 'Renamed Biz', 'description': 'Bakery', 'host_country': 'NG', 'date': '2024-02-01',
            'shares': 999, 'unit_cost_0': '1', 'unit_cost_1': 'CAD',   # ignored: not on the form
        })
        self.assertRedirects(response, reverse('networth-business-detail', args=[self.business.pk]))
        self.business.refresh_from_db()
        self.assertEqual(self.business.name, 'Renamed Biz')
        self.assertEqual(self.business.description, 'Bakery')
        self.assertEqual(self.business.host_country, 'NG')
        self.assertEqual(self.business.date, datetime.date(2024, 2, 1))
        self.assertEqual(self.business.capital(), Money(1000, 'CAD'))

    def test_location_must_be_one_of_the_users_locations(self):
        response = self.client.post(self.url, {'name': 'Owner Biz', 'host_country': 'ZZ', 'date': '2024-01-15'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('host_country', response.context['form'].errors)

    def test_description_is_optional(self):
        response = self.client.post(self.url, {'name': 'Owner Biz', 'description': '', 'host_country': 'CA',
                                               'date': '2024-01-15'})
        self.assertEqual(response.status_code, 302)


class BusinessTransactionKindTest(TestCase):
    """Business entries say what they were, and the earnings report only counts liquidations (#30)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(10000, 'CAD'))
        self.client.force_login(self.owner)

    def new_business(self, name='Biz', shares=14):
        self.saving.create_business(name=name, shares=shares, unit_cost=Money(100, 'CAD'),
                                    date=datetime.date(2025, 1, 1))
        return Business.objects.get(owner=self.owner, name=name)

    def liquidate(self, business, profit, when):
        business.liquidate(savings_account=self.saving, return_type='P', value=Money(profit, 'CAD'),
                           timestamp=timezone.make_aware(when))

    def test_funding_and_liquidation_are_labelled(self):
        business = self.new_business()
        self.liquidate(business, 0, datetime.datetime(2025, 6, 1))
        self.assertEqual(sorted(business.business_transactions.values_list('kind', flat=True)),
                         [BusinessTransaction.FUND, BusinessTransaction.LIQUIDATE])

    def test_recapitalizing_after_liquidation_funds_a_new_business(self):
        business = self.new_business()
        self.liquidate(business, 0, datetime.datetime(2025, 12, 31))
        url = reverse('networth-business-re-capitalize', args=[business.pk])
        self.client.post(url, {'savings': self.saving.pk, 'capital': '1000', 'date': '2026-01-01'})
        new = Business.objects.get(owner=self.owner, is_active=True)
        self.assertNotEqual(new.pk, business.pk)
        self.assertEqual(new.capital(), Money(1000, 'CAD'))
        self.assertEqual(new.business_transactions.get().kind, BusinessTransaction.FUND)

    def test_earnings_report_counts_only_that_years_liquidations(self):
        early = self.new_business('Early')                       # capital CAD 1400 = USD 1000
        self.liquidate(early, 140, datetime.datetime(2025, 6, 1))   # profit CAD 140 = USD 100
        late = self.new_business('Late')
        self.liquidate(late, 280, datetime.datetime(2026, 6, 1))

        capital, earnings = AggregatedAsset(self.owner, 2025).business()
        self.assertEqual(capital, Money(1000, 'USD'))
        self.assertEqual(earnings, Money(100, 'USD'))

        capital, earnings = AggregatedAsset(self.owner, 2026).business()
        self.assertEqual(earnings, Money(200, 'USD'))

    def test_earnings_report_ignores_other_debits(self):
        business = self.new_business()
        BusinessTransaction.objects.create(user=self.owner, business=business, amount=Money(700, 'CAD'),
                                           timestamp=timezone.make_aware(datetime.datetime(2025, 3, 1)),
                                           transaction_type='DR', kind=BusinessTransaction.WITHDRAW)
        self.assertEqual(AggregatedAsset(self.owner, 2025).business(), (Money(0, 'USD'), Money(0, 'USD')))

    def test_migration_labels_existing_entries(self):
        from django.apps import apps
        backfill_kind = import_module('networth.migrations.0018_business_transaction_kind').backfill_kind
        business = self.new_business()
        business.business_transactions.all().delete()
        for kind_type, description in (('DR', 'Liquidation of Biz'), ('CR', 'Plow back profit for 2024 applied'),
                                       ('CR', 'Funds from Owner Bank'), ('CR', 'Recapitalization of Biz')):
            BusinessTransaction.objects.create(user=self.owner, business=business, amount=Money(1, 'CAD'),
                                               transaction_type=kind_type, description=description, kind='')
        backfill_kind(apps, None)
        self.assertEqual(dict(business.business_transactions.values_list('description', 'kind')), {
            'Liquidation of Biz': 'LIQUIDATE', 'Plow back profit for 2024 applied': 'PLOWBACK',
            'Funds from Owner Bank': 'FUND', 'Recapitalization of Biz': 'FUND',
        })


class BusinessWithdrawTest(TestCase):
    """Taking part of a business's capital out into savings (#31)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10,
                                                unit_cost=Money(100, 'CAD'), host_country='CA')
        self.url = reverse('networth-business-withdraw', args=[self.business.pk])
        self.client.force_login(self.owner)

    def withdraw(self, amount, savings=None):
        return self.client.post(self.url, {'amount': amount, 'savings_account': (savings or self.saving).pk,
                                           'timestamp': '2026-12-01T09:00', 'description': 'School fees'})

    def amount_errors(self, response):
        self.assertEqual(response.status_code, 200)
        return ' '.join(response.context['form'].errors.get('amount', []))

    def test_withdrawal_moves_capital_into_savings(self):
        before = networth_by_currency('CAD', self.owner)
        response = self.withdraw('300')
        self.assertRedirects(response, reverse('networth-business-detail', args=[self.business.pk]))

        self.business.refresh_from_db()
        self.saving.refresh_from_db()
        self.assertEqual(self.business.shares, 7)                    # unit cost unchanged
        self.assertEqual(self.business.unit_cost, Money(100, 'CAD'))
        self.assertEqual(self.saving.value, Money(5300, 'CAD'))
        self.assertEqual(networth_by_currency('CAD', self.owner), before)
        self.assertTrue(self.business.is_active)

        entry = self.business.business_transactions.get()
        self.assertEqual((entry.kind, entry.transaction_type, entry.amount),
                         (BusinessTransaction.WITHDRAW, 'DR', Money(300, 'CAD')))
        self.assertIn('School fees', entry.description)
        self.assertTrue(SavingsTransaction.objects.filter(savings=self.saving, transaction_type='CR',
                                                          amount=Money(300, 'CAD')).exists())

    def test_amount_must_be_whole_shares_and_suggests_valid_amounts(self):
        errors = self.amount_errors(self.withdraw('250'))
        self.assertIn('CA$200.00', errors)
        self.assertIn('CA$300.00', errors)
        self.assertEqual(self.business.business_transactions.count(), 0)

    def test_all_or_more_than_the_capital_points_to_liquidation(self):
        for amount in ('1000', '1500'):
            with self.subTest(amount=amount):
                self.assertIn('liquidate', self.amount_errors(self.withdraw(amount)))
        self.business.refresh_from_db()
        self.assertEqual(self.business.shares, 10)

    def test_closed_business_cannot_be_withdrawn_from(self):
        self.business.is_active = False
        self.business.save()
        detail = reverse('networth-business-detail', args=[self.business.pk])
        self.assertRedirects(self.client.get(self.url), detail)
        self.assertRedirects(self.withdraw('300'), detail)
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(5000, 'CAD'))

    def test_only_own_accounts_in_the_business_currency(self):
        other_user_saving = Saving.objects.create(owner=make_user('other@example.com'), holder='Other Bank',
                                                  host_country='CA', value=Money(10, 'CAD'))
        naira = Saving.objects.create(owner=self.owner, holder='Naira Bank', host_country='NG',
                                      value=Money(10, 'NGN'))
        form = self.client.get(self.url).context['form']
        self.assertQuerySetEqual(form.fields['savings_account'].queryset, [self.saving])
        for account in (other_user_saving, naira):
            response = self.withdraw('300', account)
            self.assertIn('savings_account', response.context['form'].errors)
        with self.assertRaises(ValueError):
            self.business.withdraw(Money(300, 'CAD'), other_user_saving, timezone.now())


class BusinessReCapitalizeTest(TestCase):
    """Re-capitalizing starts the next financial year of a liquidated business (#32)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10,
                                                unit_cost=Money(100, 'CAD'), host_country='CA',
                                                date=datetime.date(2025, 1, 1), description='Bakery')
        self.url = reverse('networth-business-re-capitalize', args=[self.business.pk])
        self.detail = reverse('networth-business-detail', args=[self.business.pk])
        self.client.force_login(self.owner)

    def liquidate(self):
        self.business.liquidate(savings_account=self.saving, return_type='P', value=Money(0, 'CAD'),
                                timestamp=timezone.make_aware(datetime.datetime(2025, 12, 31)))
        self.saving.refresh_from_db()   # 6000 after the payout

    def recapitalize(self, capital='1200', date='2026-01-01', savings=None):
        return self.client.post(self.url, {'savings': (savings or self.saving).pk, 'capital': capital, 'date': date})

    def capital_errors(self, response):
        self.assertEqual(response.status_code, 200)
        return ' '.join(response.context['form'].errors.get('capital', []))

    def test_unliquidated_business_is_refused(self):
        self.assertRedirects(self.client.get(self.url), self.detail)
        self.assertRedirects(self.recapitalize(), self.detail)
        self.business.refresh_from_db()
        self.assertTrue(self.business.is_active)               # its capital is not lost
        self.assertEqual(Business.objects.filter(owner=self.owner).count(), 1)

    def test_starts_next_years_business_linked_to_this_one(self):
        self.liquidate()
        form = self.client.get(self.url).context['form']
        self.assertEqual(form.fields['date'].initial, datetime.date(2026, 1, 1))
        self.assertQuerySetEqual(form.fields['savings'].queryset, [self.saving])

        response = self.recapitalize('1200', '2026-01-01')
        new = Business.objects.get(owner=self.owner, is_active=True)
        self.assertRedirects(response, reverse('networth-business-detail', args=[new.pk]))
        self.assertEqual(new.previous, self.business)
        self.assertEqual((new.name, new.date, new.shares, new.unit_cost, new.description),
                         ('Owner Biz', datetime.date(2026, 1, 1), 12, Money(100, 'CAD'), 'Bakery'))
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(4800, 'CAD'))     # 6000 - 1200: capital == debit
        entry = new.business_transactions.get()
        self.assertEqual((entry.kind, entry.amount, entry.timestamp.date()),
                         (BusinessTransaction.FUND, Money(1200, 'CAD'), datetime.date(2026, 1, 1)))

    def test_cannot_recapitalize_the_same_year_twice(self):
        self.liquidate()
        self.recapitalize()
        self.assertRedirects(self.recapitalize(), self.detail)
        self.assertEqual(Business.objects.filter(owner=self.owner).count(), 2)

    def test_capital_must_be_whole_shares_and_affordable(self):
        self.liquidate()
        errors = self.capital_errors(self.recapitalize('1250'))
        self.assertIn('CA$1,200.00', errors)
        self.assertIn('CA$1,300.00', errors)
        self.assertIn('Insufficient', self.capital_errors(self.recapitalize('6100')))
        self.assertEqual(Business.objects.filter(owner=self.owner).count(), 1)

    def test_missing_account_or_early_date_is_a_form_error(self):
        self.liquidate()
        response = self.client.post(self.url, {'capital': '1200', 'date': '2026-01-01'})
        self.assertIn('savings', response.context['form'].errors)
        response = self.recapitalize(date='2024-12-31')
        self.assertIn('date', response.context['form'].errors)

    def test_business_liquidated_before_liquidation_closed_it(self):
        # Before #28 a liquidated business stayed active; it can still move on, and is closed then
        BusinessTransaction.objects.create(user=self.owner, business=self.business, amount=Money(1000, 'CAD'),
                                           transaction_type='DR', kind=BusinessTransaction.LIQUIDATE)
        self.recapitalize()
        self.business.refresh_from_db()
        self.assertFalse(self.business.is_active)
        self.assertTrue(hasattr(self.business, 'next_year'))

    def test_next_year_after_29_february(self):
        self.business.date = datetime.date(2024, 2, 29)
        self.assertEqual(self.business.next_year_start(), datetime.date(2025, 2, 28))

    def test_migration_links_past_recapitalizations(self):
        from django.apps import apps
        link = import_module('networth.migrations.0019_business_previous').link_past_recapitalizations
        later = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10, unit_cost=Money(100, 'CAD'),
                                        host_country='CA', date=datetime.date(2026, 1, 1),
                                        description='Re-capitalized from Owner Biz of 2025-01-01')
        link(apps, None)
        later.refresh_from_db()
        self.assertEqual(later.previous, self.business)


class BusinessHistoryTest(TestCase):
    """The business page shows its transactions and only the actions that apply (#33)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.saving.create_business(name='Biz', shares=10, unit_cost=Money(100, 'CAD'),
                                    date=datetime.date(2025, 1, 1))
        self.business = Business.objects.get(owner=self.owner)
        self.client.force_login(self.owner)

    def detail(self, business=None):
        return self.client.get(reverse('networth-business-detail', args=[(business or self.business).pk]))

    def links(self, response, *names):
        page = response.content.decode()
        return {name: reverse(name, args=[self.business.pk]) in page for name in names}

    def test_ledger_tracks_capital_through_withdrawal_and_liquidation(self):
        self.business.withdraw(Money(300, 'CAD'), self.saving, timezone.make_aware(datetime.datetime(2025, 3, 1)))
        self.business.liquidate(savings_account=self.saving, return_type='P', value=Money(50, 'CAD'),
                                timestamp=timezone.make_aware(datetime.datetime(2025, 12, 31)))
        rows = self.business.ledger()
        self.assertEqual([r['entry'].kind for r in rows], ['FUND', 'WITHDRAW', 'LIQUIDATE'])
        self.assertEqual([r['capital'] for r in rows],
                         [Money(1000, 'CAD'), Money(700, 'CAD'), Money(0, 'CAD')])

        response = self.detail()
        self.assertContains(response, 'Capital withdrawal')
        self.assertContains(response, 'CA$750.00')                  # liquidation payout: 700 + 50 profit
        self.assertNotContains(response, 'differs from the transactions')

    def test_active_business_offers_withdraw_and_liquidate_only(self):
        self.assertEqual(self.links(self.detail(), 'networth-business-withdraw', 'networth-business-liquidate',
                                    'networth-business-re-capitalize'),
                         {'networth-business-withdraw': True, 'networth-business-liquidate': True,
                          'networth-business-re-capitalize': False})

    def test_liquidated_business_offers_recapitalize_then_links_the_next_year(self):
        self.business.liquidate(savings_account=self.saving, return_type='P', value=Money(0, 'CAD'),
                                timestamp=timezone.make_aware(datetime.datetime(2025, 12, 31)))
        response = self.detail()
        self.assertContains(response, 'Closed')
        self.assertEqual(self.links(response, 'networth-business-withdraw', 'networth-business-liquidate',
                                    'networth-business-re-capitalize'),
                         {'networth-business-withdraw': False, 'networth-business-liquidate': False,
                          'networth-business-re-capitalize': True})

        self.saving.refresh_from_db()
        new = self.business.re_capitalize(self.saving, Money(500, 'CAD'), datetime.date(2026, 1, 1))
        response = self.detail()
        self.assertFalse(self.links(response, 'networth-business-re-capitalize')['networth-business-re-capitalize'])
        self.assertContains(response, reverse('networth-business-detail', args=[new.pk]))   # next year
        self.assertContains(self.detail(new), reverse('networth-business-detail', args=[self.business.pk]))

    def test_capital_not_explained_by_the_ledger_is_flagged(self):
        Business.objects.filter(pk=self.business.pk).update(shares=12)   # changed without an entry
        self.assertContains(self.detail(), 'differs from the')
        self.assertContains(self.detail(), 'transactions by CA$200.00')
        Business.objects.filter(pk=self.business.pk).update(shares=9)    # less than the ledger shows
        self.assertContains(self.detail(), 'transactions by CA$100.00')

    def test_business_list_shows_closed_businesses(self):
        self.business.liquidate(savings_account=self.saving, return_type='P', value=Money(0, 'CAD'),
                                timestamp=timezone.make_aware(datetime.datetime(2025, 12, 31)))
        response = self.client.get(reverse('business-list'))
        self.assertContains(response, 'Closed')
        self.assertContains(response, reverse('networth-business-detail', args=[self.business.pk]))
        self.assertContains(response, '2025-12-31')


class BusinessRevalueTest(TestCase):
    """Recording a gain or loss in value without moving cash (#34)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=12,
                                                unit_cost=Money(100, 'CAD'), host_country='CA')
        self.url = reverse('networth-business-revalue', args=[self.business.pk])
        self.client.force_login(self.owner)

    def revalue(self, value, reason='Stock write-off'):
        return self.client.post(self.url, {'new_value': value, 'timestamp': '2026-12-01T09:00', 'reason': reason})

    def value_errors(self, response):
        self.assertEqual(response.status_code, 200)
        return ' '.join(response.context['form'].errors.get('new_value', []))

    def test_write_down_changes_unit_cost_and_networth_but_not_savings(self):
        before = networth_by_currency('CAD', self.owner)
        response = self.revalue('900')
        self.assertRedirects(response, reverse('networth-business-detail', args=[self.business.pk]))

        self.business.refresh_from_db()
        self.saving.refresh_from_db()
        self.assertEqual((self.business.shares, self.business.unit_cost), (12, Money(75, 'CAD')))
        self.assertEqual(self.saving.value, Money(5000, 'CAD'))
        self.assertEqual(networth_by_currency('CAD', self.owner), before - 300)

        entry = self.business.business_transactions.get()
        self.assertEqual((entry.kind, entry.transaction_type, entry.amount),
                         (BusinessTransaction.REVALUE, 'DR', Money(300, 'CAD')))
        self.assertIn('Stock write-off', entry.description)
        self.assertEqual(SavingsTransaction.objects.count(), 0)

    def test_write_up_is_a_credit(self):
        self.revalue('1500')
        self.business.refresh_from_db()
        self.assertEqual(self.business.unit_cost, Money(125, 'CAD'))
        entry = self.business.business_transactions.get()
        self.assertEqual((entry.transaction_type, entry.amount), ('CR', Money(300, 'CAD')))
        self.assertEqual(self.business.ledger()[-1]['change'], Money(300, 'CAD'))

    def test_value_not_reachable_to_the_cent_suggests_nearest(self):
        errors = self.value_errors(self.revalue('1000'))      # 1000 / 12 shares isn't a whole cent
        self.assertIn('CA$0.12', errors)                      # step: 12 shares x 0.01
        self.assertIn('CA$999.96', errors)
        self.assertIn('CA$1,000.08', errors)

    def test_zero_same_value_and_missing_reason_are_rejected(self):
        self.assertIn('liquidated', self.value_errors(self.revalue('0')))
        self.assertIn('current value', self.value_errors(self.revalue('1200')))
        response = self.revalue('900', reason='')
        self.assertIn('reason', response.context['form'].errors)
        self.assertEqual(self.business.business_transactions.count(), 0)

    def test_closed_business_cannot_be_revalued(self):
        self.business.is_active = False
        self.business.save()
        detail = reverse('networth-business-detail', args=[self.business.pk])
        self.assertRedirects(self.revalue('900'), detail)
        with self.assertRaises(ValueError):
            self.business.revalue(Money(900, 'CAD'), timezone.now(), 'x')


class BusinessProfitTest(TestCase):
    """Keeping profit in the business (plow back) or paying it out (distribute) (#35)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=12,
                                                unit_cost=Money(100, 'CAD'), host_country='CA',
                                                date=datetime.date(2025, 1, 1))
        self.plow_url = reverse('networth-business-plow-back', args=[self.business.pk])
        self.distribute_url = reverse('networth-business-distribute', args=[self.business.pk])
        self.detail = reverse('networth-business-detail', args=[self.business.pk])
        self.client.force_login(self.owner)

    def plow_back(self, profit, when='2025-12-31T17:00'):
        return self.client.post(self.plow_url, {'profit': profit, 'timestamp': when})

    def distribute(self, amount, savings=None):
        return self.client.post(self.distribute_url, {'amount': amount, 'savings_account': (savings or self.saving).pk,
                                                      'timestamp': '2025-12-31T17:00', 'description': 'Year end'})

    def test_plow_back_raises_unit_cost_and_moves_to_the_next_year(self):
        self.assertRedirects(self.plow_back('240'), self.detail)
        self.business.refresh_from_db()
        self.saving.refresh_from_db()
        self.assertEqual((self.business.shares, self.business.unit_cost, self.business.date),
                         (12, Money(120, 'CAD'), datetime.date(2026, 1, 1)))
        self.assertEqual(self.saving.value, Money(5000, 'CAD'))
        entry = self.business.business_transactions.get()
        self.assertEqual((entry.kind, entry.transaction_type, entry.amount),
                         (BusinessTransaction.PLOWBACK, 'CR', Money(240, 'CAD')))
        self.assertIn('2025-01-01', entry.description)

    def test_plow_back_must_be_reachable_exactly(self):
        response = self.plow_back('100')          # 1300 / 12 shares isn't a whole cent
        errors = ' '.join(response.context['form'].errors['profit'])
        self.assertIn('CA$99.96', errors)
        self.assertIn('CA$100.08', errors)
        self.business.refresh_from_db()
        self.assertEqual(self.business.date, datetime.date(2025, 1, 1))

    def test_plow_back_cannot_be_dated_before_the_year_started(self):
        response = self.plow_back('240', when='2024-12-31T17:00')
        self.assertIn('timestamp', response.context['form'].errors)

    def test_distribution_pays_savings_and_leaves_capital_alone(self):
        self.assertRedirects(self.distribute('333.33'), self.detail)
        self.business.refresh_from_db()
        self.saving.refresh_from_db()
        self.assertEqual(self.business.capital(), Money(1200, 'CAD'))
        self.assertEqual(self.saving.value, Money(Decimal('5333.33'), 'CAD'))
        entry = self.business.business_transactions.get()
        self.assertEqual((entry.kind, entry.transaction_type), (BusinessTransaction.DIVIDEND, 'DR'))
        self.assertEqual(self.business.ledger()[-1]['change'], Money(0, 'CAD'))     # no capital change
        self.assertTrue(SavingsTransaction.objects.filter(savings=self.saving, transaction_type='CR').exists())

    def test_distribution_only_into_own_account(self):
        other = Saving.objects.create(owner=make_user('other@example.com'), holder='Other Bank',
                                      host_country='CA', value=Money(10, 'CAD'))
        self.assertIn('savings_account', self.distribute('100', other).context['form'].errors)
        with self.assertRaises(ValueError):
            self.business.distribute(Money(100, 'CAD'), other, timezone.now())

    def test_closed_business_refuses_both(self):
        self.business.is_active = False
        self.business.save()
        self.assertRedirects(self.plow_back('240'), self.detail)
        self.assertRedirects(self.distribute('100'), self.detail)

    def test_earnings_report_counts_retained_and_distributed_profit(self):
        self.plow_back('240')                     # CAD 240 = USD (240 / 1.4)
        self.distribute('140')                    # CAD 140 = USD 100
        capital, earnings = AggregatedAsset(self.owner, 2025).business()
        self.assertEqual(capital, Money(0, 'USD'))          # nothing liquidated
        self.assertEqual(earnings.amount.quantize(Decimal('0.01')), Decimal('271.43'))
        self.assertEqual(AggregatedAsset(self.owner, 2026).business()[1], Money(0, 'USD'))


class BusinessInjectTest(TestCase):
    """Adding capital to an active business from savings (#36)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = Business.objects.create(owner=self.owner, name='Owner Biz', shares=10,
                                                unit_cost=Money(100, 'CAD'), host_country='CA')
        self.url = reverse('networth-business-inject', args=[self.business.pk])
        self.client.force_login(self.owner)

    def inject(self, amount, savings=None):
        return self.client.post(self.url, {'amount': amount, 'savings_account': (savings or self.saving).pk,
                                           'timestamp': '2026-12-01T09:00', 'description': 'New oven'})

    def amount_errors(self, response):
        self.assertEqual(response.status_code, 200)
        return ' '.join(response.context['form'].errors.get('amount', []))

    def test_injection_moves_savings_into_capital(self):
        before = networth_by_currency('CAD', self.owner)
        response = self.inject('300')
        self.assertRedirects(response, reverse('networth-business-detail', args=[self.business.pk]))

        self.business.refresh_from_db()
        self.saving.refresh_from_db()
        self.assertEqual((self.business.shares, self.business.unit_cost), (13, Money(100, 'CAD')))
        self.assertEqual(self.saving.value, Money(4700, 'CAD'))
        self.assertEqual(networth_by_currency('CAD', self.owner), before)

        entry = self.business.business_transactions.get()
        self.assertEqual((entry.kind, entry.transaction_type, entry.amount),
                         (BusinessTransaction.INJECT, 'CR', Money(300, 'CAD')))
        self.assertIn('New oven', entry.description)
        self.assertTrue(SavingsTransaction.objects.filter(savings=self.saving, transaction_type='DR',
                                                          amount=Money(300, 'CAD')).exists())
        self.assertEqual(self.business.ledger()[-1]['change'], Money(300, 'CAD'))
        self.assertContains(self.client.get(reverse('networth-business-detail', args=[self.business.pk])),
                            'Capital injection')

    def test_amount_must_be_whole_shares_and_affordable(self):
        errors = self.amount_errors(self.inject('250'))
        self.assertIn('CA$200.00', errors)
        self.assertIn('CA$300.00', errors)
        self.assertIn('Insufficient', self.amount_errors(self.inject('5100')))
        self.business.refresh_from_db()
        self.assertEqual(self.business.shares, 10)

    def test_closed_business_is_refused(self):
        self.business.is_active = False
        self.business.save()
        detail = reverse('networth-business-detail', args=[self.business.pk])
        self.assertRedirects(self.client.get(self.url), detail)
        self.assertRedirects(self.inject('300'), detail)
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(5000, 'CAD'))

    def test_only_own_accounts_in_the_business_currency(self):
        other = Saving.objects.create(owner=make_user('other@example.com'), holder='Other Bank',
                                      host_country='CA', value=Money(10000, 'CAD'))
        naira = Saving.objects.create(owner=self.owner, holder='Naira Bank', host_country='NG',
                                      value=Money(10000, 'NGN'))
        form = self.client.get(self.url).context['form']
        self.assertQuerySetEqual(form.fields['savings_account'].queryset, [self.saving])
        for account in (other, naira):
            self.assertIn('savings_account', self.inject('300', account).context['form'].errors)
        with self.assertRaises(ValueError):
            self.business.inject(Money(300, 'CAD'), other, timezone.now())

    def test_injection_is_not_counted_as_earnings(self):
        self.inject('300')
        self.assertEqual(AggregatedAsset(self.owner, 2026).business(), (Money(0, 'USD'), Money(0, 'USD')))


class BusinessCreateTest(TestCase):
    """Starting a business from a savings account (#37)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        add_location(self.owner, 'GH', 'Ghana')
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.url = reverse('networth-business-create', args=[self.saving.pk])
        self.client.force_login(self.owner)

    def create(self, url=None, **overrides):
        data = {'name': 'Bakery', 'date': '2026-03-15', 'shares': '10', 'unit_cost_0': '100',
                'unit_cost_1': 'CAD', 'host_country': 'GH', 'savings_account': self.saving.pk}
        data.update(overrides)
        return self.client.post(url or self.url, data)

    def test_creates_business_and_lands_on_its_page(self):
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)       # no naive-datetime warning
            response = self.create()
        business = Business.objects.get(owner=self.owner)
        self.assertRedirects(response, reverse('networth-business-detail', args=[business.pk]))
        self.assertEqual((business.name, business.date, business.capital()),
                         ('Bakery', datetime.date(2026, 3, 15), Money(1000, 'CAD')))
        self.assertEqual(business.host_country, 'GH')            # the chosen location, not the account's
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(4000, 'CAD'))

        local = timezone.get_default_timezone()
        for entry in (business.business_transactions.get(), SavingsTransaction.objects.get(savings=self.saving)):
            self.assertTrue(timezone.is_aware(entry.timestamp))
            self.assertEqual(entry.timestamp.astimezone(local).date(), datetime.date(2026, 3, 15))

    def test_duplicate_active_name_is_rejected_but_closed_ones_are_fine(self):
        Business.objects.create(owner=self.owner, name='Bakery', shares=1, unit_cost=Money(1, 'CAD'),
                                host_country='CA', is_active=False)
        Business.objects.create(owner=self.owner, name='Shop', shares=1, unit_cost=Money(1, 'CAD'),
                                host_country='CA')
        response = self.create(name='shop ')
        self.assertIn('name', response.context['form'].errors)
        self.assertEqual(self.create().status_code, 302)        # 'Bakery' only exists closed

    def test_invalid_shares_or_unit_cost_is_a_form_error(self):
        for overrides in ({'shares': 'abc'}, {'unit_cost_0': ''}):
            with self.subTest(**overrides):
                response = self.create(**overrides)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors)
        self.assertFalse(Business.objects.filter(owner=self.owner).exists())

    def test_insufficient_funds_and_currency_mismatch(self):
        self.assertIn('Insufficient', str(self.create(shares='60').context['form'].errors['savings_account']))
        self.assertIn('account in NGN', str(self.create(unit_cost_1='NGN').context['form'].errors['savings_account']))

    def test_savings_page_preselects_its_account_and_currency(self):
        form = self.client.get(self.url).context['form']
        self.assertEqual(form.initial['savings_account'], self.saving.pk)
        self.assertEqual(form.initial['unit_cost'], [None, 'CAD'])

    def test_start_from_the_list_choosing_the_account(self):
        other = make_user('other@example.com')
        theirs = Saving.objects.create(owner=other, holder='Other Bank', host_country='CA', value=Money(5000, 'CAD'))
        url = reverse('networth-business-add')
        form = self.client.get(url).context['form']
        self.assertQuerySetEqual(form.fields['savings_account'].queryset, [self.saving])

        response = self.create(url=url, savings_account=theirs.pk)
        self.assertIn('savings_account', response.context['form'].errors)
        theirs.refresh_from_db()
        self.assertEqual(theirs.value, Money(5000, 'CAD'))

        self.assertEqual(self.create(url=url).status_code, 302)
        self.saving.refresh_from_db()
        self.assertEqual(self.saving.value, Money(4000, 'CAD'))


class BusinessPagesTest(TestCase):
    """The list and detail pages show this year's earnings and flag a year that is over."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.client.force_login(self.owner)

    def start(self, name, date):
        return self.saving.create_business(name=name, shares=10, unit_cost=Money(100, 'CAD'), date=date)

    def test_year_over_is_flagged_and_earnings_are_listed(self):
        today = timezone.localdate()
        old = self.start('Old Shop', today.replace(year=today.year - 1) - datetime.timedelta(days=1))
        new = self.start('New Shop', today)
        new.distribute(Money(50, 'CAD'), self.saving, timezone.now())
        self.assertTrue(old.year_is_over())
        self.assertFalse(new.year_is_over())

        response = self.client.get(reverse('business-list'))
        self.assertEqual(response.context['year_over'], [old])
        earnings = {row['business'].name: row['period'].earnings for row in response.context['rows']}
        self.assertEqual(earnings, {'Old Shop': Money(0, 'CAD'), 'New Shop': Money(50, 'CAD')})
        self.assertEqual(dict(response.context['by_currency'])['CAD']['earnings'], Money(50, 'CAD'))

        self.assertTrue(self.client.get(reverse('networth-business-detail', args=[old.pk])).context['year_over'])
        self.assertFalse(self.client.get(reverse('networth-business-detail', args=[new.pk])).context['year_over'])

    def test_closed_business_is_not_flagged_and_lists_its_earnings(self):
        today = timezone.localdate()
        biz = self.start('Shop', today.replace(year=today.year - 2))
        biz.liquidate(savings_account=self.saving, timestamp=timezone.now(), return_type='P', value=Money(120, 'CAD'))
        self.assertFalse(biz.year_is_over())
        response = self.client.get(reverse('business-list'))
        self.assertEqual(response.context['year_over'], [])
        self.assertEqual(response.context['closed'][0]['earnings'], Money(120, 'CAD'))

    def test_action_pages_show_the_business(self):
        biz = self.start('Shop', timezone.localdate())
        for name in ('networth-business-liquidate', 'networth-business-withdraw', 'networth-business-plow-back'):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[biz.pk]))
                self.assertEqual(response.context['business'], biz)
                self.assertTrue(response.context['explanation'])
        self.assertTrue(self.client.get(reverse('networth-business-liquidate', args=[biz.pk])).context['danger'])


class BusinessPerformanceTest(TestCase):
    """Per-year performance worked out from the ledger, and across linked years (#38)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(10000, 'CAD'))
        self.business = self.saving.create_business(name='Biz', shares=10, unit_cost=Money(100, 'CAD'),
                                                    date=datetime.date(2025, 1, 1))
        self.client.force_login(self.owner)

    @staticmethod
    def at(month, day, year=2025):
        return timezone.make_aware(datetime.datetime(year, month, day, 12))

    def test_a_full_year(self):
        b = self.business
        b.inject(Money(200, 'CAD'), self.saving, self.at(2, 1))                 # 12 shares
        b.withdraw(Money(100, 'CAD'), self.saving, self.at(3, 1))               # 11 shares, capital 1100
        b.revalue(Money(1089, 'CAD'), self.at(4, 1), 'Stock write-off')        # -11, unit cost 99
        b.distribute(Money(50, 'CAD'), self.saving, self.at(6, 1))
        b.liquidate(savings_account=self.saving, return_type='P', value=Money(100, 'CAD'),
                    timestamp=self.at(12, 31))                                   # payout 1189

        [p] = b.periods()
        self.assertEqual((p.start, p.end, p.liquidated), (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31), True))
        self.assertEqual((p.funded, p.added, p.withdrawn, p.revaluation),
                         (Money(1000, 'CAD'), Money(200, 'CAD'), Money(100, 'CAD'), Money(-11, 'CAD')))
        self.assertEqual((p.paid_out, p.exit_gain, p.earnings), (Money(50, 'CAD'), Money(100, 'CAD'), Money(150, 'CAD')))
        self.assertEqual(p.capital_in, Money(1200, 'CAD'))
        self.assertEqual(p.return_pct, Decimal('12.5'))
        self.assertEqual(p.closing, Money(0, 'CAD'))

        usd = AggregatedAsset(self.owner, 2025).business()[1]                    # same earnings, in USD
        self.assertEqual(usd.amount.quantize(Decimal('0.01')), (Decimal(150) / Decimal('1.4')).quantize(Decimal('0.01')))

    def test_plow_back_closes_a_year_and_the_row_carries_on(self):
        self.business.plow_back(Money(200, 'CAD'), self.at(12, 31))               # unit cost 120, next year 2026
        first, second = self.business.periods()
        self.assertEqual((first.start, first.end, first.kept, first.return_pct),
                         (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31), Money(200, 'CAD'), Decimal('20.0')))
        self.assertEqual((second.start, second.end, second.opening, second.capital_in),
                         (datetime.date(2026, 1, 1), None, Money(1200, 'CAD'), Money(1200, 'CAD')))
        self.assertEqual(second.earnings, Money(0, 'CAD'))

    def test_history_follows_recapitalized_years(self):
        self.business.liquidate(savings_account=self.saving, return_type='P', value=Money(300, 'CAD'),
                                timestamp=self.at(12, 31))
        self.saving.refresh_from_db()
        new = self.business.re_capitalize(self.saving, Money(1300, 'CAD'), datetime.date(2026, 1, 1))
        new.distribute(Money(130, 'CAD'), self.saving, self.at(6, 30, 2026))

        for business in (self.business, new):
            history = business.history()
            self.assertEqual([(p.start, p.earnings) for p in history],
                             [(datetime.date(2025, 1, 1), Money(300, 'CAD')),
                              (datetime.date(2026, 1, 1), Money(130, 'CAD'))])

        page = self.client.get(reverse('networth-business-detail', args=[new.pk]))
        self.assertContains(page, 'All years')
        self.assertContains(page, 'CA$430.00')            # total earnings
        self.assertContains(page, '10.0%')                # 130 / 1300 this year

    def test_detail_page_shows_performance(self):
        page = self.client.get(reverse('networth-business-detail', args=[self.business.pk]))
        self.assertContains(page, 'Performance')
        self.assertContains(page, '0.0%')
        self.assertNotContains(page, 'All years')         # only one year so far


class BusinessReverseTest(TestCase):
    """Undoing the latest entry with an equal and opposite one (#39)."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.business = self.saving.create_business(name='Biz', shares=12, unit_cost=Money(100, 'CAD'),
                                                    date=datetime.date(2025, 1, 1))     # savings now 3800
        self.client.force_login(self.owner)

    @staticmethod
    def at(month, day):
        return timezone.make_aware(datetime.datetime(2025, month, day, 12))

    def reverse_url(self, entry):
        return reverse('networth-business-reverse', args=[self.business.pk, entry.pk])

    def reverse_latest(self, **extra):
        entry = self.business.reversible_entry()
        data = {'timestamp': '2025-12-31T18:00', 'reason': 'Entered by mistake'}
        data.update(extra)
        return entry, self.client.post(self.reverse_url(entry), data)

    def refresh(self):
        self.business.refresh_from_db()
        self.saving.refresh_from_db()

    def assert_ledger_matches_capital(self):
        self.assertEqual(self.business.ledger()[-1]['capital'], self.business.capital())

    def test_reversing_a_withdrawal_puts_shares_and_savings_back(self):
        self.business.withdraw(Money(300, 'CAD'), self.saving, self.at(3, 1))
        entry, response = self.reverse_latest()
        self.assertRedirects(response, reverse('networth-business-detail', args=[self.business.pk]))
        self.refresh()
        self.assertEqual((self.business.shares, self.saving.value), (12, Money(3800, 'CAD')))
        reversal = entry.reversed_by
        self.assertEqual((reversal.kind, reversal.transaction_type, reversal.amount),
                         (BusinessTransaction.WITHDRAW, 'CR', Money(300, 'CAD')))
        self.assertEqual(reversal.savings_entry.transaction_type, 'DR')
        self.assertIn('Entered by mistake', reversal.description)
        self.assert_ledger_matches_capital()
        self.assertContains(self.client.get(reverse('networth-business-detail', args=[self.business.pk])), 'reversed')

    def test_reversing_an_injection(self):
        self.business.inject(Money(300, 'CAD'), self.saving, self.at(3, 1))
        self.reverse_latest()
        self.refresh()
        self.assertEqual((self.business.shares, self.saving.value), (12, Money(3800, 'CAD')))
        self.assert_ledger_matches_capital()

    def test_reversing_a_revaluation(self):
        self.business.revalue(Money(900, 'CAD'), self.at(3, 1), 'Write-off')
        self.reverse_latest()
        self.refresh()
        self.assertEqual(self.business.unit_cost, Money(100, 'CAD'))
        self.assert_ledger_matches_capital()

    def test_reversing_a_plow_back_restores_year_and_earnings(self):
        self.business.plow_back(Money(240, 'CAD'), self.at(12, 31))
        self.reverse_latest()
        self.refresh()
        self.assertEqual((self.business.unit_cost, self.business.date), (Money(100, 'CAD'), datetime.date(2025, 1, 1)))
        [period] = self.business.periods()
        self.assertEqual((period.start, period.end, period.earnings), (datetime.date(2025, 1, 1), None, Money(0, 'CAD')))
        self.assertEqual(AggregatedAsset(self.owner, 2025).business()[1], Money(0, 'USD'))
        self.assert_ledger_matches_capital()

    def test_reversing_a_distribution(self):
        self.business.distribute(Money(500, 'CAD'), self.saving, self.at(6, 1))
        self.reverse_latest()
        self.refresh()
        self.assertEqual(self.saving.value, Money(3800, 'CAD'))
        self.assertEqual(AggregatedAsset(self.owner, 2025).business()[1], Money(0, 'USD'))

    def test_cannot_take_back_more_than_the_account_has(self):
        self.business.distribute(Money(500, 'CAD'), self.saving, self.at(6, 1))
        Saving.objects.filter(pk=self.saving.pk).update(value=Money(100, 'CAD'))   # spent since
        entry, response = self.reverse_latest()
        self.assertEqual(response.status_code, 200)
        self.assertIn('Insufficient', str(response.context['form'].non_field_errors()))
        self.assertFalse(BusinessTransaction.objects.filter(reverses=entry).exists())

    def test_only_the_latest_unreversed_entry(self):
        fund = self.business.business_transactions.get()
        self.assertIsNone(self.business.reversible_entry())                     # funding can't be undone
        self.assertRedirects(self.client.get(self.reverse_url(fund)),
                             reverse('networth-business-detail', args=[self.business.pk]))

        self.business.inject(Money(100, 'CAD'), self.saving, self.at(2, 1))
        first = self.business.business_transactions.latest('pk')
        self.business.withdraw(Money(200, 'CAD'), self.saving, self.at(3, 1))
        second = self.business.business_transactions.latest('pk')
        self.assertEqual(self.client.get(self.reverse_url(first)).status_code, 302)   # not the latest
        self.reverse_latest()
        self.assertEqual(self.business.reversible_entry(), first)              # earlier one is next
        self.reverse_latest()
        self.refresh()
        self.assertEqual((self.business.shares, self.saving.value), (12, Money(3800, 'CAD')))
        self.assertIsNone(self.business.reversible_entry())
        self.assertTrue(hasattr(second, 'reversed_by'))

    def test_older_cash_entry_asks_for_the_account(self):
        self.business.withdraw(Money(300, 'CAD'), self.saving, self.at(3, 1))
        entry = self.business.reversible_entry()
        BusinessTransaction.objects.filter(pk=entry.pk).update(savings_entry=None)   # as before the link existed
        form = self.client.get(self.reverse_url(entry)).context['form']
        self.assertIn('savings_account', form.fields)
        self.reverse_latest(savings_account=self.saving.pk)
        self.refresh()
        self.assertEqual(self.saving.value, Money(3800, 'CAD'))

    def test_reversal_cannot_be_dated_before_the_entry(self):
        self.business.withdraw(Money(300, 'CAD'), self.saving, self.at(3, 1))
        _, response = self.reverse_latest(timestamp='2025-02-01T12:00')
        self.assertIn('timestamp', response.context['form'].errors)

    def test_closed_business_is_refused(self):
        self.business.revalue(Money(900, 'CAD'), self.at(3, 1), 'Write-off')
        entry = self.business.business_transactions.latest('pk')
        self.business.liquidate(savings_account=self.saving, return_type='P', value=Money(0, 'CAD'),
                                timestamp=self.at(12, 31))
        self.assertRedirects(self.client.get(self.reverse_url(entry)),
                             reverse('networth-business-detail', args=[self.business.pk]))


class FixedAssetTestBase(TestCase):

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(50000, 'CAD'))
        self.client.force_login(self.owner)

    def make_asset(self, value=20000, savings=None):
        return FixedAsset.acquire(owner=self.owner, name='Cottage', value=Money(value, 'CAD'),
                                  date=datetime.date(2026, 1, 15), host_country='CA', savings_account=savings)

    def url(self, name, asset, *args):
        return reverse(f'networth-fixed-asset-{name}', args=[asset.pk, *args])

    def at(self, month, day):
        return timezone.make_aware(datetime.datetime(2026, month, day, 9, 0))

    def refresh(self, *objects):
        for obj in objects:
            obj.refresh_from_db()


class FixedAssetCreateTest(FixedAssetTestBase):
    """Adding a fixed asset: bought from savings, or already owned."""

    def post(self, url=None, **data):
        payload = {'name': 'Cottage', 'value_0': '20000', 'value_1': 'CAD', 'date': '2026-01-15',
                   'savings_account': self.saving.pk, 'host_country': 'CA', 'growth_rate': '3',
                   'description': 'Lakeside'}
        payload.update(data)
        return self.client.post(url or reverse('networth-fixed-asset-add'), payload)

    def test_bought_from_savings(self):
        response = self.post()
        asset = FixedAsset.objects.get()
        self.assertRedirects(response, self.url('detail', asset))
        self.assertEqual((asset.value, asset.host_country, asset.growth_rate, asset.description),
                         (Money(20000, 'CAD'), 'CA', 3.0, 'Lakeside'))
        self.refresh(self.saving)
        self.assertEqual(self.saving.value, Money(30000, 'CAD'))
        entry = asset.fixed_asset_transactions.get()
        self.assertEqual((entry.kind, entry.transaction_type), (FixedAssetTransaction.PURCHASE, 'CR'))
        self.assertEqual(entry.savings_entry.transaction_type, 'DR')
        self.assertEqual(asset.cost(), Money(20000, 'CAD'))

    def test_already_owned_moves_no_cash(self):
        self.post(savings_account='')
        asset = FixedAsset.objects.get()
        self.refresh(self.saving)
        self.assertEqual(self.saving.value, Money(50000, 'CAD'))
        self.assertIsNone(asset.fixed_asset_transactions.get().savings_entry)

    def test_from_a_savings_page_presets_the_account(self):
        url = reverse('networth-fixed-asset-create', args=[self.saving.pk])
        form = self.client.get(url).context['form']
        self.assertEqual(form.initial['savings_account'], self.saving.pk)
        self.assertRedirects(self.post(url), self.url('detail', FixedAsset.objects.get()))

    def test_refuses_wrong_currency_short_funds_and_other_users_accounts(self):
        self.assertIn('savings_account', self.post(value_1='NGN').context['form'].errors)
        self.assertIn('savings_account', self.post(value_0='60000').context['form'].errors)
        other = Saving.objects.create(owner=make_user('other@example.com'), holder='Other', host_country='CA',
                                      value=Money(90000, 'CAD'))
        self.assertIn('savings_account', self.post(savings_account=other.pk).context['form'].errors)
        self.assertEqual(self.client.get(reverse('networth-fixed-asset-create', args=[other.pk])).status_code, 404)
        self.assertFalse(FixedAsset.objects.exists())


class FixedAssetOwnershipTest(FixedAssetTestBase):

    def test_other_users_get_404(self):
        asset = self.make_asset()
        self.client.force_login(make_user('other@example.com'))
        for name in ('detail', 'update', 'revalue', 'improve', 'expense', 'sell', 'rent', 'rent-collect'):
            self.assertEqual(self.client.get(self.url(name, asset)).status_code, 404, name)
        self.assertEqual(self.client.post(self.url('rent-stop', asset)).status_code, 404)


class FixedAssetValueTest(FixedAssetTestBase):

    def test_revalue_and_reverse(self):
        asset = self.make_asset()
        response = self.client.post(self.url('revalue', asset), {'new_value': '25000', 'timestamp': '2026-06-01T09:00',
                                                                 'reason': 'Valuation'})
        self.assertRedirects(response, self.url('detail', asset))
        self.refresh(asset)
        self.assertEqual(asset.value, Money(25000, 'CAD'))
        self.assertEqual(asset.ledger()[-1]['value'], Money(25000, 'CAD'))
        self.assertEqual(asset.cost(), Money(20000, 'CAD'))

        entry = asset.reversible_entry()
        self.client.post(self.url('reverse', asset, entry.pk), {'timestamp': '2026-06-02T09:00', 'reason': 'Typo'})
        self.refresh(asset)
        self.assertEqual(asset.value, Money(20000, 'CAD'))
        self.assertIsNone(asset.reversible_entry())     # only the purchase is left

    def test_improvement_adds_to_value_and_cost_and_reverses(self):
        asset = self.make_asset(savings=self.saving)
        self.client.post(self.url('improve', asset), {'amount': '5000', 'savings_account': self.saving.pk,
                                                      'timestamp': '2026-03-01T09:00', 'description': 'Deck'})
        self.refresh(asset, self.saving)
        self.assertEqual((asset.value, asset.cost(), self.saving.value),
                         (Money(25000, 'CAD'), Money(25000, 'CAD'), Money(25000, 'CAD')))

        asset.reverse_entry(asset.reversible_entry(), self.at(3, 2), 'Wrong asset')
        self.refresh(asset, self.saving)
        self.assertEqual((asset.value, asset.cost(), self.saving.value),
                         (Money(20000, 'CAD'), Money(20000, 'CAD'), Money(30000, 'CAD')))

    def test_expense_leaves_value_and_reduces_income(self):
        asset = self.make_asset()
        self.client.post(self.url('expense', asset), {'amount': '300', 'savings_account': self.saving.pk,
                                                      'timestamp': '2026-03-01T09:00', 'description': 'Plumber'})
        self.refresh(asset, self.saving)
        self.assertEqual(asset.value, Money(20000, 'CAD'))
        self.assertEqual(self.saving.value, Money(49700, 'CAD'))
        self.assertEqual(asset.income(2026)['net'], Money(-300, 'CAD'))

    def test_insufficient_funds_refused(self):
        asset = self.make_asset()
        response = self.client.post(self.url('improve', asset), {'amount': '60000', 'savings_account': self.saving.pk,
                                                                 'timestamp': '2026-03-01T09:00'})
        self.assertIn('Insufficient', ' '.join(response.context['form'].errors['amount']))


class FixedAssetRentTest(FixedAssetTestBase):

    def test_shift_months_handles_year_end_and_short_months(self):
        self.assertEqual(shift_months(datetime.date(2025, 12, 1), 12), datetime.date(2026, 12, 1))
        self.assertEqual(shift_months(datetime.date(2025, 12, 1), 1), datetime.date(2026, 1, 1))
        self.assertEqual(shift_months(datetime.date(2026, 1, 31), 1), datetime.date(2026, 2, 28))
        rent = Rent(amount=Decimal('100'), date=datetime.date(2025, 12, 1), duration=12, period='M')
        self.assertEqual(rent.due_date(), datetime.date(2026, 12, 1))     # used to crash

    def test_let_collect_and_reverse(self):
        asset = self.make_asset()
        response = self.client.post(self.url('rent', asset), {'amount': '1200', 'duration': '1', 'period': 'Y',
                                                              'date': '2026-02-01', 'savings_account': ''})
        self.assertRedirects(response, self.url('detail', asset))
        self.refresh(asset)
        rent = asset.rent
        self.assertEqual(rent.due_date(), datetime.date(2026, 2, 1))      # first rent due on the start date
        self.assertEqual(asset.gross_yield(), Decimal('6.0'))

        self.client.post(self.url('rent-collect', asset), {'amount': '1200', 'savings_account': self.saving.pk,
                                                           'timestamp': '2026-02-01T10:00'})
        self.refresh(rent, self.saving)
        self.assertEqual(rent.due_date(), datetime.date(2027, 2, 1))
        self.assertEqual(self.saving.value, Money(51200, 'CAD'))
        entry = asset.fixed_asset_transactions.get(kind=FixedAssetTransaction.RENT)
        self.assertEqual((entry.period_start, entry.savings_entry.transaction_type), (datetime.date(2026, 2, 1), 'CR'))
        self.assertEqual(asset.income(2026)['rent'], Money(1200, 'CAD'))
        self.assertEqual(asset.value, Money(20000, 'CAD'))

        asset.reverse_entry(asset.reversible_entry(), self.at(2, 2), 'Bounced')
        self.refresh(rent, self.saving)
        self.assertEqual(rent.due_date(), datetime.date(2026, 2, 1))
        self.assertEqual(self.saving.value, Money(50000, 'CAD'))
        self.assertEqual(asset.income(2026)['rent'], Money(0, 'CAD'))

    def test_first_rent_received_at_start(self):
        asset = self.make_asset()
        asset.start_tenancy(Decimal('100'), datetime.date(2026, 3, 1), 1, 'M', self.saving)
        self.assertEqual(asset.rent.due_date(), datetime.date(2026, 4, 1))
        self.assertEqual(asset.income()['rent'], Money(100, 'CAD'))

    def test_overdue_and_end_resume_are_post_only(self):
        asset = self.make_asset()
        asset.start_tenancy(Decimal('100'), timezone.localdate() - datetime.timedelta(days=3), 1, 'M')
        self.assertTrue(asset.rent.is_overdue())
        self.assertContains(self.client.get(reverse('fixed-asset-list')), 'Rent to collect')

        self.assertEqual(self.client.get(self.url('rent-stop', asset)).status_code, 405)
        self.client.post(self.url('rent-stop', asset))
        self.refresh(asset.rent)
        self.assertFalse(asset.rent.is_active)
        self.assertRedirects(self.client.get(self.url('rent-collect', asset)), self.url('detail', asset))
        self.client.post(self.url('rent-restore', asset))
        self.refresh(asset.rent)
        self.assertTrue(asset.rent.is_active)

    def test_cannot_start_a_second_tenancy(self):
        asset = self.make_asset()
        asset.start_tenancy(Decimal('100'), datetime.date(2026, 3, 1), 1, 'M')
        self.assertRedirects(self.client.get(self.url('rent', asset)), self.url('detail', asset))

    def test_edit_tenancy_only_the_current_one(self):
        asset = self.make_asset()
        rent = asset.start_tenancy(Decimal('100'), datetime.date(2026, 3, 1), 1, 'M')
        response = self.client.post(self.url('rent-update', asset, rent.pk),
                                    {'amount': '150', 'duration': '1', 'period': 'M', 'date': '2026-03-01',
                                     'paid_until': '2026-05-01'})
        self.assertRedirects(response, self.url('detail', asset))
        self.refresh(rent)
        self.assertEqual((rent.amount, rent.due_date()), (Decimal('150'), datetime.date(2026, 5, 1)))
        self.assertRedirects(self.client.get(self.url('rent-update', asset, rent.pk + 99)), self.url('detail', asset))


class FixedAssetSaleTest(FixedAssetTestBase):

    def test_sale_pays_savings_and_takes_it_off_the_books(self):
        asset = self.make_asset(savings=self.saving)
        asset.start_tenancy(Decimal('100'), datetime.date(2026, 3, 1), 1, 'M')
        before = networth_by_currency('CAD', self.owner)
        response = self.client.post(self.url('sell', asset), {'price': '23000', 'savings_account': self.saving.pk,
                                                              'timestamp': '2026-09-01T09:00'})
        self.assertRedirects(response, self.url('detail', asset))
        self.refresh(asset, self.saving)
        self.assertFalse(asset.is_active)
        self.assertFalse(asset.rent.is_active)
        self.assertEqual(self.saving.value, Money(53000, 'CAD'))
        self.assertEqual(networth_by_currency('CAD', self.owner), before + 3000)
        self.assertNotIn(asset, get_assets_liabilities(owner=self.owner)['fixed_asset'])
        self.assertEqual(asset.ledger()[-1]['value'], Money(0, 'CAD'))

        value, earnings = AggregatedAsset(self.owner, 2026).real_estate()
        self.assertAlmostEqual(float(value.amount), 20000 / 1.4, places=2)
        self.assertAlmostEqual(float(earnings.amount), 3000 / 1.4, places=2)

        # A sold asset takes no more actions
        for name in ('revalue', 'improve', 'expense', 'sell', 'rent'):
            self.assertRedirects(self.client.get(self.url(name, asset)), self.url('detail', asset))
        self.assertIsNone(asset.reversible_entry())
        self.assertContains(self.client.get(reverse('fixed-asset-list')), 'Sold')

    def test_disposal_for_nothing_needs_no_account(self):
        asset = self.make_asset()
        self.client.post(self.url('sell', asset), {'price': '0', 'savings_account': '', 'timestamp': '2026-09-01T09:00'})
        self.refresh(asset)
        self.assertFalse(asset.is_active)
        response = self.client.post(self.url('sell', self.make_asset_named('Truck')),
                                    {'price': '10', 'savings_account': '', 'timestamp': '2026-09-01T09:00'})
        self.assertIn('savings_account', response.context['form'].errors)

    def make_asset_named(self, name):
        return FixedAsset.acquire(owner=self.owner, name=name, value=Money(500, 'CAD'),
                                  date=datetime.date(2026, 1, 1), host_country='CA')


class LiabilityTestBase(TestCase):

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(5000, 'CAD'))
        self.client.force_login(self.owner)

    def at(self, month, day):
        return timezone.make_aware(datetime.datetime(2026, month, day, 9, 0))

    def make_loan(self, amount=1000, settle=1100, due=None):
        return BorrowedFund.take(owner=self.owner, source='Lender', amount=Money(amount, 'CAD'),
                                 settlement_amount=Money(settle, 'CAD'), date=self.at(1, 10),
                                 terminal_date=due or self.at(12, 31), host_country='CA',
                                 savings_account=self.saving)

    def url(self, name, loan, *args):
        return reverse(f'networth-liability-{name}', args=[loan.pk, *args])

    def refresh(self, *objects):
        for obj in objects:
            obj.refresh_from_db()


class LiabilityCreateTest(LiabilityTestBase):

    def post(self, url=None, **data):
        payload = {'source': 'Bank', 'borrowed_amount_0': '1000', 'borrowed_amount_1': 'CAD',
                   'settlement_amount_0': '1100', 'settlement_amount_1': 'CAD', 'date': '2026-01-10T09:00',
                   'terminal_date': '2026-12-31T09:00', 'savings_account': self.saving.pk, 'host_country': 'CA',
                   'description': 'Car'}
        payload.update(data)
        return self.client.post(url or reverse('networth-liability-create'), payload)

    def test_borrowing_pays_savings_and_records_interest(self):
        response = self.post()
        loan = BorrowedFund.objects.get()
        self.assertRedirects(response, self.url('detail', loan))
        self.refresh(self.saving)
        self.assertEqual(self.saving.value, Money(6000, 'CAD'))
        self.assertEqual((loan.settlement_amount, loan.host_country), (Money(1100, 'CAD'), 'CA'))
        self.assertEqual([e.kind for e in loan.borrowed_fund_transactions.order_by('pk')],
                         [BorrowedFundTransaction.BORROW, BorrowedFundTransaction.CHARGE])
        self.assertEqual(loan.ledger()[-1]['owed'], Money(1100, 'CAD'))
        self.assertEqual(loan.totals()['charges'], Money(100, 'CAD'))

    def test_from_external_funds_presets_the_account(self):
        url = reverse('networth-borrow-fund', args=[self.saving.pk])
        self.assertEqual(self.client.get(url).context['form'].initial['savings_account'], self.saving.pk)
        self.assertRedirects(self.post(url), self.url('detail', BorrowedFund.objects.get()))

    def test_refuses_bad_input_and_other_users_accounts(self):
        self.assertIn('settlement_amount', self.post(settlement_amount_0='900').context['form'].errors)
        self.assertIn('savings_account', self.post(borrowed_amount_1='NGN', settlement_amount_1='NGN').context['form'].errors)
        self.assertIn('terminal_date', self.post(terminal_date='2025-01-01T09:00').context['form'].errors)
        other = Saving.objects.create(owner=make_user('other@example.com'), holder='Other', host_country='CA',
                                      value=Money(10, 'CAD'))
        self.assertIn('savings_account', self.post(savings_account=other.pk).context['form'].errors)
        self.assertEqual(self.client.get(reverse('networth-borrow-fund', args=[other.pk])).status_code, 404)
        self.assertFalse(BorrowedFund.objects.exists())


class LiabilityOwnershipTest(LiabilityTestBase):

    def test_other_users_get_404(self):
        loan = self.make_loan()
        self.client.force_login(make_user('other@example.com'))
        for name in ('detail', 'update', 'repay', 'borrow-more', 'charge', 'forgive'):
            self.assertEqual(self.client.get(self.url(name, loan)).status_code, 404, name)


class LiabilityRepayTest(LiabilityTestBase):

    def repay(self, loan, amount):
        return self.client.post(self.url('repay', loan), {'amount': amount, 'savings_account': self.saving.pk,
                                                          'timestamp': '2026-03-01T09:00'})

    def test_partial_then_full_repayment_settles(self):
        loan = self.make_loan()
        self.assertRedirects(self.repay(loan, '600'), self.url('detail', loan))
        self.refresh(loan, self.saving)
        self.assertEqual((loan.settlement_amount, self.saving.value, loan.is_active),
                         (Money(500, 'CAD'), Money(5400, 'CAD'), True))
        self.assertEqual(loan.repaid_pct(), 54)
        self.assertIn('Only', ' '.join(self.repay(loan, '501').context['form'].errors['amount']))

        before = networth_by_currency('CAD', self.owner)
        self.repay(loan, '500')
        self.refresh(loan, self.saving)
        self.assertFalse(loan.is_active)
        self.assertEqual(networth_by_currency('CAD', self.owner), before)
        self.assertNotIn(loan, get_assets_liabilities(owner=self.owner)['liabilities'])
        self.assertIsNotNone(loan.settled_on())
        self.assertContains(self.client.get(reverse('liability-list')), 'Settled')
        self.assertRedirects(self.client.get(self.url('repay', loan)), self.url('detail', loan))

        # Undoing the payment that settled it reopens the loan
        entry = loan.reversible_entry()
        self.client.post(self.url('reverse', loan, entry.pk), {'timestamp': '2026-03-02T09:00', 'reason': 'Bounced'})
        self.refresh(loan, self.saving)
        self.assertTrue(loan.is_active)
        self.assertEqual((loan.settlement_amount, self.saving.value), (Money(500, 'CAD'), Money(5400, 'CAD')))

    def test_repayment_needs_funds_and_own_account(self):
        loan = self.make_loan(amount=1000, settle=9000)
        self.assertIn('Insufficient', ' '.join(self.repay(loan, '8000').context['form'].errors['amount']))
        other = Saving.objects.create(owner=make_user('other@example.com'), holder='Other', host_country='CA',
                                      value=Money(99999, 'CAD'))
        response = self.client.post(self.url('repay', loan), {'amount': '10', 'savings_account': other.pk,
                                                              'timestamp': '2026-03-01T09:00'})
        self.assertIn('savings_account', response.context['form'].errors)


class LiabilityChangesTest(LiabilityTestBase):

    def test_borrow_more_charge_and_forgive(self):
        loan = self.make_loan()
        self.client.post(self.url('borrow-more', loan), {'amount': '500', 'savings_account': self.saving.pk,
                                                          'timestamp': '2026-02-01T09:00'})
        self.client.post(self.url('charge', loan), {'amount': '50', 'timestamp': '2026-03-01T09:00', 'reason': 'Late fee'})
        self.refresh(loan, self.saving)
        self.assertEqual((loan.settlement_amount, self.saving.value), (Money(1650, 'CAD'), Money(6500, 'CAD')))
        self.client.post(self.url('forgive', loan), {'amount': '1650', 'timestamp': '2026-04-01T09:00', 'reason': 'Gift'})
        self.refresh(loan, self.saving)
        self.assertFalse(loan.is_active)
        self.assertEqual(self.saving.value, Money(6500, 'CAD'))
        self.assertEqual(loan.totals(), {'borrowed': Money(1500, 'CAD'), 'charges': Money(150, 'CAD'),
                                         'repaid': Money(0, 'CAD'), 'forgiven': Money(1650, 'CAD')})
        self.assertEqual(loan.ledger()[-1]['owed'], Money(0, 'CAD'))

    def test_reverse_borrow_more_takes_cash_back(self):
        loan = self.make_loan()
        entry = loan.borrow_more(Money(500, 'CAD'), self.saving, self.at(2, 1))
        loan.reverse_entry(entry, self.at(2, 2), 'Duplicate')
        self.refresh(loan, self.saving)
        self.assertEqual((loan.settlement_amount, self.saving.value), (Money(1100, 'CAD'), Money(6000, 'CAD')))

    def test_original_borrowing_is_not_reversible(self):
        loan = self.make_loan(settle=1000)
        self.assertIsNone(loan.reversible_entry())
        entry = loan.borrowed_fund_transactions.get()
        self.assertRedirects(self.client.get(self.url('reverse', loan, entry.pk)), self.url('detail', loan))

    def test_overdue_shows_on_list_and_edit_keeps_amounts(self):
        loan = self.make_loan(due=timezone.now() - datetime.timedelta(days=2))
        self.assertTrue(loan.is_overdue())
        self.assertContains(self.client.get(reverse('liability-list')), 'Repayment due')
        response = self.client.post(self.url('update', loan), {'source': 'New Lender', 'terminal_date': '2027-06-30T09:00',
                                                               'host_country': 'CA', 'description': ''})
        self.assertRedirects(response, self.url('detail', loan))
        self.refresh(loan)
        self.assertEqual((loan.source, loan.settlement_amount, loan.is_overdue()),
                         ('New Lender', Money(1100, 'CAD'), False))
        self.assertEqual(loan.to_usd(), Money(Decimal('1100') / Decimal('1.4'), 'USD'))


class StockTestBase(TestCase):

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.saving = Saving.objects.create(owner=self.owner, holder='Owner Bank', host_country='CA',
                                            value=Money(10000, 'CAD'))
        self.client.force_login(self.owner)

    def at(self, month, day):
        return timezone.make_aware(datetime.datetime(2026, month, day, 9, 0))

    def make_stock(self, units=100, price=10, savings=None):
        return Stock.acquire(owner=self.owner, holder='Maple', stock_type='Shares', units=units,
                             price=Money(price, 'CAD'), date=datetime.date(2026, 1, 5), host_country='CA',
                             savings_account=savings)

    def url(self, name, stock, *args):
        return reverse(f'networth-stock-{name}', args=[stock.pk, *args])

    def refresh(self, *objects):
        for obj in objects:
            obj.refresh_from_db()


class StockCreateTest(StockTestBase):

    def post(self, url=None, **data):
        payload = {'holder': 'Maple', 'stock_type': 'Shares', 'units': '100', 'unit_cost_0': '10',
                   'unit_cost_1': 'CAD', 'date_bought': '2026-01-05', 'savings_account': self.saving.pk,
                   'host_country': 'CA', 'description': ''}
        payload.update(data)
        return self.client.post(url or reverse('networth-stock-add'), payload)

    def test_bought_from_savings(self):
        response = self.post()
        stock = Stock.objects.get()
        self.assertRedirects(response, self.url('detail', stock))
        self.refresh(self.saving)
        self.assertEqual(self.saving.value, Money(9000, 'CAD'))
        self.assertTrue(stock.is_active())
        self.assertEqual((stock.value(), stock.cost()), (Money(1000, 'CAD'), Money(1000, 'CAD')))
        entry = stock.stock_transactions.get()
        self.assertEqual((entry.kind, entry.units, entry.savings_entry.transaction_type), (StockTransaction.BUY, 100, 'DR'))
        self.assertIsNone(stock.reversible_entry())     # the first purchase can't be reversed

    def test_already_owned_and_from_savings_page(self):
        self.post(savings_account='')
        self.refresh(self.saving)
        self.assertEqual(self.saving.value, Money(10000, 'CAD'))
        url = reverse('networth-stock-create', args=[self.saving.pk])
        self.assertEqual(self.client.get(url).context['form'].initial['savings_account'], self.saving.pk)

    def test_refuses_short_funds_wrong_currency_and_other_users_accounts(self):
        self.assertIn('savings_account', self.post(units='2000').context['form'].errors)
        self.assertIn('savings_account', self.post(unit_cost_1='NGN').context['form'].errors)
        other = Saving.objects.create(owner=make_user('other@example.com'), holder='Other', host_country='CA',
                                      value=Money(99999, 'CAD'))
        self.assertIn('savings_account', self.post(savings_account=other.pk).context['form'].errors)
        self.assertEqual(self.client.get(reverse('networth-stock-create', args=[other.pk])).status_code, 404)
        self.assertFalse(Stock.objects.exists())


class StockOwnershipTest(StockTestBase):

    def test_other_users_get_404(self):
        stock = self.make_stock()
        self.client.force_login(make_user('other@example.com'))
        for name in ('detail', 'update', 'buy', 'sell', 'dividend', 'price'):
            self.assertEqual(self.client.get(self.url(name, stock)).status_code, 404, name)
        self.assertNotContains(self.client.get(reverse('networth-stock-prices')), 'Maple')


class StockTradingTest(StockTestBase):

    def test_buy_more_averages_cost_and_reverses(self):
        stock = self.make_stock()
        self.client.post(self.url('buy', stock), {'units': '100', 'price': '12', 'savings_account': self.saving.pk,
                                                  'timestamp': '2026-02-01T09:00'})
        self.refresh(stock, self.saving)
        self.assertEqual((stock.units, stock.unit_cost, stock.unit_price),
                         (200, Money(11, 'CAD'), Money(12, 'CAD')))
        self.assertEqual(self.saving.value, Money(8800, 'CAD'))
        self.assertEqual(stock.ledger()[-1]['value'], Money(2400, 'CAD'))

        stock.reverse_entry(stock.reversible_entry(), self.at(2, 2), 'Duplicate')
        self.refresh(stock, self.saving)
        self.assertEqual((stock.units, stock.unit_cost, stock.unit_price), (100, Money(10, 'CAD'), Money(10, 'CAD')))
        self.assertEqual(self.saving.value, Money(10000, 'CAD'))
        self.assertEqual(stock.ledger()[-1]['units'], 100)

    def test_price_update_changes_value_not_cost(self):
        stock = self.make_stock()
        before = networth_by_currency('CAD', self.owner)
        self.client.post(self.url('price', stock), {'price': '13', 'timestamp': '2026-03-01T09:00'})
        self.refresh(stock)
        self.assertEqual((stock.value(), stock.cost(), stock.gain_pct()), (Money(1300, 'CAD'), Money(1000, 'CAD'), Decimal('30.0')))
        self.assertEqual(networth_by_currency('CAD', self.owner), before + 300)
        self.assertEqual(stock.ledger()[-1]['value'], Money(1300, 'CAD'))
        stock.reverse_entry(stock.reversible_entry(), self.at(3, 2), 'Wrong')
        self.refresh(stock)
        self.assertEqual(stock.unit_price, Money(10, 'CAD'))

    def test_bulk_price_update(self):
        maple = self.make_stock()
        birch = Stock.acquire(owner=self.owner, holder='Birch', stock_type='Shares', units=10, price=Money(5, 'CAD'),
                              date=datetime.date(2026, 1, 5), host_country='CA')
        response = self.client.post(reverse('networth-stock-prices'),
                                    {f'price_{maple.pk}': '11', f'price_{birch.pk}': '5', 'timestamp': '2026-03-01T09:00'})
        self.assertRedirects(response, reverse('stock-list'))
        self.refresh(maple, birch)
        self.assertEqual((maple.unit_price, birch.unit_price), (Money(11, 'CAD'), Money(5, 'CAD')))
        self.assertFalse(birch.stock_transactions.filter(kind=StockTransaction.PRICE).exists())

    def test_partial_then_full_sale(self):
        stock = self.make_stock()
        self.client.post(self.url('sell', stock), {'units': '40', 'proceeds': '500', 'savings_account': self.saving.pk,
                                                   'timestamp': '2026-04-01T09:00'})
        self.refresh(stock, self.saving)
        self.assertEqual((stock.units, stock.is_active(), self.saving.value), (60, True, Money(10500, 'CAD')))
        self.assertEqual(stock.income(2026)['realised'], Money(100, 'CAD'))
        self.assertIn('units', self.client.post(self.url('sell', stock), {
            'units': '61', 'proceeds': '1', 'savings_account': self.saving.pk, 'timestamp': '2026-04-02T09:00'}).context['form'].errors)

        self.client.post(self.url('sell', stock), {'units': '60', 'proceeds': '540', 'savings_account': self.saving.pk,
                                                   'timestamp': '2026-05-01T09:00'})
        self.refresh(stock)
        self.assertFalse(stock.is_active())
        self.assertEqual(stock.income(2026)['realised'], Money(40, 'CAD'))     # +100 then -60
        self.assertNotIn(stock, get_assets_liabilities(owner=self.owner)['stocks'])
        self.assertRedirects(self.client.get(self.url('buy', stock)), self.url('detail', stock))
        self.assertContains(self.client.get(reverse('stock-list')), 'Sold')

        cost, earnings = AggregatedAsset(self.owner, 2026).stock()
        self.assertAlmostEqual(float(cost.amount), 1000 / 1.4, places=2)
        self.assertAlmostEqual(float(earnings.amount), 40 / 1.4, places=2)

        # Undoing the sale that closed it reopens the holding
        stock.reverse_entry(stock.reversible_entry(), self.at(5, 2), 'Cancelled')
        self.refresh(stock)
        self.assertEqual((stock.units, stock.is_active()), (60, True))
        self.assertEqual(stock.ledger()[-1]['units'], 60)

    def test_dividend_is_income_and_leaves_value(self):
        stock = self.make_stock()
        self.client.post(self.url('dividend', stock), {'amount': '25', 'savings_account': self.saving.pk,
                                                       'timestamp': '2026-06-01T09:00'})
        self.refresh(stock, self.saving)
        self.assertEqual((stock.value(), self.saving.value), (Money(1000, 'CAD'), Money(10025, 'CAD')))
        self.assertEqual(stock.income(2026)['dividends'], Money(25, 'CAD'))
        self.assertEqual(AggregatedAsset(self.owner, 2026).stock()[1].amount.quantize(Decimal('0.01')),
                         (Decimal(25) / Decimal('1.4')).quantize(Decimal('0.01')))

    def test_edit_keeps_units_and_prices(self):
        stock = self.make_stock()
        response = self.client.post(self.url('update', stock), {'holder': 'Maple Co', 'stock_type': 'TFSA',
                                                                 'host_country': 'CA', 'description': 'Long term'})
        self.assertRedirects(response, self.url('detail', stock))
        self.refresh(stock)
        self.assertEqual((stock.holder, stock.stock_type, stock.units), ('Maple Co', 'TFSA', 100))


class SavingsTestBase(TestCase):
    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.other = make_user('other@example.com')
        add_location(self.owner, 'NG', 'Nigeria')
        self.cad = Saving.objects.create(owner=self.owner, holder='Scotia', category='TFSA', host_country='CA',
                                         value=Money(1000, 'CAD'))
        self.cad2 = Saving.objects.create(owner=self.owner, holder='RBC', category='Chequing', host_country='NG',
                                          value=Money(200, 'CAD'))
        self.ngn = Saving.objects.create(owner=self.owner, holder='GTB', category='Savings', host_country='NG',
                                         value=Money(500000, 'NGN'))
        self.theirs = Saving.objects.create(owner=self.other, holder='Theirs', host_country='CA',
                                            value=Money(1000, 'CAD'))
        self.client.force_login(self.owner)

    def refresh(self, *accounts):
        for account in accounts:
            account.refresh_from_db()


class SavingsOwnershipTest(SavingsTestBase):
    """Only the owner's accounts are reachable or offered."""

    def test_another_users_account_is_not_found(self):
        for name in ('networth-saving-detail', 'networth-saving-update', 'networth-inject-fund',
                     'networth-reward-fund'):
            with self.subTest(page=name):
                url = reverse(name, args=[self.theirs.pk])
                self.assertEqual(self.client.get(url).status_code, 404)
                if name != 'networth-saving-detail':
                    self.assertEqual(self.client.post(url, {}).status_code, 404)

    def test_fund_flow_lists_only_own_accounts(self):
        accounts = self.client.get(reverse('networth-external-fund-home')).context['object_list']
        self.assertNotIn(self.theirs, accounts)
        self.assertEqual(len(accounts), 3)

    def test_transfer_and_convert_offer_only_own_accounts(self):
        for name in ('saving-counter-transfer', 'saving-conversion'):
            with self.subTest(page=name):
                form = self.client.get(reverse(name) + f'?from={self.theirs.pk}').context['form']
                for field in form.fields.values():
                    if hasattr(field, 'queryset'):
                        self.assertNotIn(self.theirs, field.queryset)
                self.assertNotIn('donor_account', form.initial)
                self.assertNotIn('source_account', form.initial)

        response = self.client.post(reverse('saving-counter-transfer'), {
            'donor_account': self.theirs.pk, 'receiver_account': self.cad.pk, 'amount': '10',
            'date': '2026-12-01T10:00'})
        self.assertIn('donor_account', response.context['form'].errors)
        self.refresh(self.theirs)
        self.assertEqual(self.theirs.value, Money(1000, 'CAD'))


class SavingsPagesTest(SavingsTestBase):

    def test_open_an_account(self):
        response = self.client.post(reverse('networth-saving-create'), {
            'holder': 'Tangerine', 'category': 'Savings', 'value_0': '300', 'value_1': 'CAD',
            'date': '2026-12-01', 'host_country': 'CA'})
        account = Saving.objects.get(holder='Tangerine')
        self.assertRedirects(response, reverse('networth-saving-detail', args=[account.pk]))
        self.assertEqual((account.owner, account.value), (self.owner, Money(300, 'CAD')))

    def test_edit_keeps_the_balance(self):
        url = reverse('networth-saving-update', args=[self.cad.pk])
        response = self.client.post(url, {'holder': 'Scotiabank', 'category': 'TFSA', 'date': '2020-01-01',
                                          'host_country': 'NG', 'value_0': '9', 'value_1': 'CAD'})
        self.assertRedirects(response, reverse('networth-saving-detail', args=[self.cad.pk]))
        self.refresh(self.cad)
        self.assertEqual((self.cad.holder, self.cad.host_country, self.cad.value),
                         ('Scotiabank', 'NG', Money(1000, 'CAD')))

    def test_detail_shows_running_balance_and_this_years_flows(self):
        self.client.post(reverse('networth-inject-fund', args=[self.cad.pk]),
                         {'amount_0': '250', 'amount_1': 'CAD', 'date': timezone.now().strftime('%Y-%m-%dT%H:%M'),
                          'description': 'Salary'})
        self.client.post(reverse('networth-reward-fund', args=[self.cad.pk]),
                         {'amount_0': '50', 'amount_1': 'CAD', 'date': timezone.now().strftime('%Y-%m-%dT%H:%M'),
                          'description': 'Dinner'})
        context = self.client.get(reverse('networth-saving-detail', args=[self.cad.pk])).context
        self.assertEqual([row['balance'] for row in context['ledger']], [Money(1200, 'CAD'), Money(1250, 'CAD')])
        self.assertEqual(context['flows'], {'in': Money(250, 'CAD'), 'out': Money(50, 'CAD')})

    def test_list_totals_by_currency(self):
        context = self.client.get(reverse('savings-list')).context
        by_currency = dict(context['by_currency'])
        self.assertEqual(by_currency['CAD']['balance'], Money(1200, 'CAD'))
        self.assertEqual(by_currency['NGN']['balance'], Money(500000, 'NGN'))
        self.assertEqual(len(context['savings']), 3)


class SavingsMoneyTest(SavingsTestBase):

    def test_add_funds_and_take_out(self):
        url = reverse('networth-inject-fund', args=[self.cad.pk])
        response = self.client.post(url, {'amount_0': '100', 'amount_1': 'CAD', 'date': '2026-12-01T10:00'})
        self.assertRedirects(response, reverse('networth-saving-detail', args=[self.cad.pk]))
        url = reverse('networth-reward-fund', args=[self.cad.pk])
        self.assertIn('amount', self.client.post(url, {'amount_0': '1100.01', 'amount_1': 'CAD',
                                                       'date': '2026-12-01T10:00'}).context['form'].errors)
        self.client.post(url, {'amount_0': '1100', 'amount_1': 'CAD', 'date': '2026-12-01T10:00'})
        self.refresh(self.cad)
        self.assertEqual(self.cad.value, Money(0, 'CAD'))

    def transfer(self, **overrides):
        data = {'donor_account': self.cad.pk, 'receiver_account': self.cad2.pk, 'amount': '300',
                'date': '2026-12-01T10:00'}
        data.update(overrides)
        return self.client.post(reverse('saving-counter-transfer'), data)

    def test_transfer_between_locations_in_the_same_currency(self):
        response = self.transfer()
        self.assertRedirects(response, reverse('networth-saving-detail', args=[self.cad.pk]))
        self.refresh(self.cad, self.cad2)
        self.assertEqual((self.cad.value, self.cad2.value), (Money(700, 'CAD'), Money(500, 'CAD')))
        entries = SavingsTransaction.objects.filter(savings__in=[self.cad, self.cad2])
        self.assertEqual(sorted(e.description for e in entries), ['Transfer from Scotia', 'Transfer to RBC'])
        self.assertTrue(all(timezone.is_aware(e.timestamp) for e in entries))

    def test_transfer_refusals(self):
        self.assertIn('receiver_account', self.transfer(receiver_account=self.ngn.pk).context['form'].errors)
        self.assertIn('receiver_account', self.transfer(receiver_account=self.cad.pk).context['form'].errors)
        self.assertIn('amount', self.transfer(amount='1000.01').context['form'].errors)
        self.refresh(self.cad)
        self.assertEqual(self.cad.value, Money(1000, 'CAD'))

    def convert(self, **overrides):
        data = {'source_account': self.cad.pk, 'receiver_account': self.ngn.pk, 'amount_0': '100',
                'amount_1': 'CAD', 'exchange_rate_0': '1150', 'exchange_rate_1': 'NGN',
                'timestamp': '2026-12-01T10:00'}
        data.update(overrides)
        return self.client.post(reverse('saving-conversion'), data)

    def test_convert_by_amount_sent_or_received(self):
        self.assertRedirects(self.convert(), reverse('networth-saving-detail', args=[self.cad.pk]))
        self.refresh(self.cad, self.ngn)
        self.assertEqual((self.cad.value, self.ngn.value), (Money(900, 'CAD'), Money(615000, 'NGN')))

        self.convert(amount_0='23000', amount_1='NGN')          # what arrives: 20 CAD at 1150
        self.refresh(self.cad, self.ngn)
        self.assertEqual((self.cad.value, self.ngn.value), (Money(880, 'CAD'), Money(638000, 'NGN')))

    def test_convert_refusals_are_field_errors(self):
        self.assertIn('receiver_account', self.convert(receiver_account=self.cad2.pk).context['form'].errors)
        self.assertIn('amount', self.convert(amount_0='2000').context['form'].errors)
        response = self.convert(source_account='')                 # no crash on a missing account
        self.assertIn('source_account', response.context['form'].errors)
        self.refresh(self.cad)
        self.assertEqual(self.cad.value, Money(1000, 'CAD'))


class InvestmentTestBase(TestCase):
    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.other = make_user('other@example.com')
        self.saving = Saving.objects.create(owner=self.owner, holder='Scotia', host_country='CA',
                                            value=Money(10000, 'CAD'))
        self.payout = Saving.objects.create(owner=self.owner, holder='RBC', host_country='CA', value=Money(0, 'CAD'))
        self.theirs = Saving.objects.create(owner=self.other, holder='Theirs', host_country='CA',
                                            value=Money(10000, 'CAD'))
        self.client.force_login(self.owner)

    def invest(self, start=datetime.date(2025, 1, 1), principal=1000, rate=5, duration=365):
        return self.saving.create_investment(holder='EQ Bank', principal=Money(principal, 'CAD'), rate=rate,
                                             start_date=start, duration=duration, category='GIC')

    def refresh(self, *objects):
        for obj in objects:
            obj.refresh_from_db()


class InvestmentCreateTest(InvestmentTestBase):

    def post(self, url, **overrides):
        data = {'holder': 'EQ Bank', 'category': 'GIC', 'savings_account': self.saving.pk, 'principal_0': '2000',
                'principal_1': 'CAD', 'rate': '4.5', 'start_date': '2026-03-01', 'duration': '365',
                'host_country': 'CA'}
        data.update(overrides)
        return self.client.post(url, data)

    def test_create_from_the_list(self):
        response = self.post(reverse('networth-investment-add'))
        inv = Investment.objects.get(owner=self.owner)
        self.assertRedirects(response, reverse('networth-investment-detail', args=[inv.pk]))
        self.refresh(self.saving)
        self.assertEqual(self.saving.value, Money(8000, 'CAD'))
        local = timezone.get_default_timezone()
        for entry in (inv.investment_transactions.get(), SavingsTransaction.objects.get(savings=self.saving)):
            self.assertEqual(entry.timestamp.astimezone(local).date(), datetime.date(2026, 3, 1))

    def test_savings_page_preselects_and_others_accounts_are_refused(self):
        url = reverse('networth-investment-create', args=[self.saving.pk])
        self.assertEqual(self.client.get(url).context['form'].initial['savings_account'], self.saving.pk)
        self.assertEqual(self.client.get(reverse('networth-investment-create', args=[self.theirs.pk])).status_code, 404)
        response = self.post(reverse('networth-investment-add'), savings_account=self.theirs.pk)
        self.assertIn('savings_account', response.context['form'].errors)
        self.assertIn('savings_account', self.post(url, principal_0='20000').context['form'].errors)
        self.assertFalse(Investment.objects.filter(owner=self.owner).exists())


class InvestmentOwnershipTest(InvestmentTestBase):

    def test_another_users_investment_is_not_found(self):
        theirs = self.theirs.create_investment(holder='X', principal=Money(100, 'CAD'), rate=5,
                                               start_date=datetime.date(2025, 1, 1), duration=30, category='GIC')
        for name in ('networth-investment-detail', 'networth-investment-update', 'networth-investment-rollover',
                     'networth-investment-terminate'):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name, args=[theirs.pk])).status_code, 404)

    def test_payout_accounts_are_only_the_owners(self):
        inv = self.invest()
        for name in ('networth-investment-rollover', 'networth-investment-terminate'):
            with self.subTest(page=name):
                form = self.client.get(reverse(name, args=[inv.pk])).context['form']
                self.assertNotIn(self.theirs, form.fields['savings_account'].queryset)


class InvestmentLifecycleTest(InvestmentTestBase):

    def test_close_pays_savings_and_counts_earnings(self):
        inv = self.invest()
        url = reverse('networth-investment-terminate', args=[inv.pk])
        response = self.client.post(url, {'amount': '1050', 'savings_account': self.payout.pk,
                                          'timestamp': '2026-01-02T10:00'})
        self.assertRedirects(response, reverse('networth-investment-detail', args=[inv.pk]))
        self.refresh(inv, self.payout)
        self.assertFalse(inv.is_active)
        self.assertEqual(self.payout.value, Money(1050, 'CAD'))
        self.assertEqual(inv.earned(), Money(50, 'CAD'))
        self.assertEqual(AggregatedAsset(self.owner, 2026).investments()[1].amount.quantize(Decimal('0.01')),
                         Decimal('35.71'))                                # 50 CAD at 1.4
        self.assertRedirects(self.client.get(url), reverse('networth-investment-detail', args=[inv.pk]))

    def test_rollover_reinvesting_interest(self):
        inv = self.invest()
        response = self.client.post(reverse('networth-investment-rollover', args=[inv.pk]), {
            'interest': '50', 'option': 'PI', 'start_date': '2026-01-01', 'rate': '4', 'duration': '180'})
        new = Investment.objects.get(owner=self.owner, is_active=True)
        self.assertRedirects(response, reverse('networth-investment-detail', args=[new.pk]))
        self.refresh(inv)
        self.assertEqual((new.principal, new.rate, new.duration), (Money(1050, 'CAD'), 4, 180))
        self.assertEqual(inv.earned(), Money(50, 'CAD'))                     # counted as earned
        self.assertEqual(new.investment_transactions.get().transaction_type, 'CR')
        self.assertEqual(AggregatedAsset(self.owner, 2026).investments()[1].amount.quantize(Decimal('0.01')),
                         Decimal('35.71'))

    def test_rollover_paying_interest_out(self):
        inv = self.invest()
        url = reverse('networth-investment-rollover', args=[inv.pk])
        data = {'interest': '50', 'option': 'PO', 'start_date': '2026-01-01', 'rate': '4', 'duration': '180'}
        self.assertIn('savings_account', self.client.post(url, data).context['form'].errors)
        self.client.post(url, dict(data, savings_account=self.payout.pk))
        new = Investment.objects.get(owner=self.owner, is_active=True)
        self.refresh(self.payout)
        self.assertEqual((new.principal, self.payout.value), (Money(1000, 'CAD'), Money(50, 'CAD')))

    def test_list_flags_matured_and_lists_closed(self):
        matured = self.invest(start=datetime.date(2024, 1, 1))
        current = self.invest(start=timezone.localdate(), principal=500)
        done = self.invest(start=datetime.date(2025, 1, 1), principal=200)
        done.terminate(Money(210, 'CAD'), self.payout, timezone.now())
        context = self.client.get(reverse('investment-list')).context
        self.assertEqual(context['attention'], [matured])
        self.assertEqual(context['investments'], [matured, current])
        self.assertEqual([(row['investment'], row['earned']) for row in context['closed']], [(done, Money(10, 'CAD'))])
        self.assertTrue(self.client.get(reverse('networth-investment-detail', args=[done.pk])).context['earned'])


class FixRolloverEarningsTest(InvestmentTestBase):
    """Rollovers made before the fix get their interest counted as earnings."""

    def old_rollover(self, inv, start, interest, reinvest):
        """What the old rollover code wrote: a CR on the old investment, nothing on the new."""
        from .models import InvestmentTransaction, start_of_day
        when = start_of_day(start)
        inv.is_active = False
        inv.save()
        if reinvest:
            InvestmentTransaction.objects.create(user=self.owner, investment=inv, amount=inv.principal + interest,
                                                 timestamp=when, transaction_type='CR',
                                                 description='Principal and interest reinvested')
            principal = inv.principal + interest
        else:
            description = f'Interest from {inv}'
            InvestmentTransaction.objects.create(user=self.owner, investment=inv, amount=inv.principal,
                                                 timestamp=when, transaction_type='CR', description=description)
            SavingsTransaction.objects.create(user=self.owner, savings=self.payout, amount=interest, timestamp=when,
                                              transaction_type='CR', description=description)
            principal = inv.principal
        return Investment.objects.create(owner=self.owner, holder=inv.holder, principal=principal, rate=4,
                                         start_date=start, duration=365, host_country='CA', category='GIC')

    def test_old_rollovers_are_repaired(self):
        from django.core.management import call_command
        from io import StringIO
        first = self.invest(start=datetime.date(2024, 1, 1))
        second = self.old_rollover(first, datetime.date(2025, 1, 1), Money(50, 'CAD'), reinvest=False)
        third = self.old_rollover(second, datetime.date(2026, 1, 1), Money(40, 'CAD'), reinvest=True)

        call_command('fix_rollover_earnings', stdout=StringIO())          # dry run changes nothing
        self.assertIsNone(first.earned())

        call_command('fix_rollover_earnings', '--fix', stdout=StringIO())
        self.assertEqual((first.earned(), second.earned()), (Money(50, 'CAD'), Money(40, 'CAD')))
        self.assertEqual([e.transaction_type for e in second.ledger()], ['CR', 'DR'])
        self.assertEqual(third.investment_transactions.get().amount, Money(1040, 'CAD'))
        self.assertEqual(AggregatedAsset(self.owner, 2025).investments()[1].amount.quantize(Decimal('0.01')),
                         Decimal('35.71'))                                 # 50 CAD at 1.4

        out = StringIO()
        call_command('fix_rollover_earnings', '--fix', stdout=out)          # nothing left to do
        self.assertIn('No old rollovers', out.getvalue())


class FundFlowTest(SavingsTestBase):
    """Fund Flow: a year's money in and out, by currency and in USD, and the account actions."""

    def move(self, name, account, amount, back=True, minutes_ago=0, **data):
        url = reverse(name, args=[account.pk]) + ('?back=flow' if back else '')
        when = timezone.localtime() - datetime.timedelta(minutes=minutes_ago)
        return self.client.post(url, {'amount_0': amount, 'amount_1': str(account.value.currency),
                                      'date': when.strftime('%Y-%m-%dT%H:%M'), **data})

    def test_year_totals_by_currency_and_in_usd(self):
        self.move('networth-inject-fund', self.cad, '280', minutes_ago=2, description='Salary')
        self.move('networth-reward-fund', self.cad, '140', minutes_ago=1, description='Dinner')
        self.move('networth-inject-fund', self.ngn, '150000')
        context = self.client.get(reverse('networth-external-fund-home')).context
        by_currency = dict(context['by_currency'])
        self.assertEqual(by_currency['CAD'], {'in': Money(280, 'CAD'), 'out': Money(140, 'CAD'),
                                              'net': Money(140, 'CAD')})
        self.assertEqual(context['usd']['in'], Money(300, 'USD'))
        self.assertEqual(context['usd']['out'], Money(100, 'USD'))
        self.assertEqual(context['usd']['net'], Money(200, 'USD'))
        self.assertEqual([e['description'] for e in context['entries']], ['', 'Dinner', 'Salary'])
        cad = next(a for a in context['accounts'] if a.pk == self.cad.pk)
        self.assertEqual(cad.flow, {'in': Money(280, 'CAD'), 'out': Money(140, 'CAD')})

    def test_history_filter_and_other_years(self):
        self.move('networth-inject-fund', self.cad, '10')
        self.move('networth-reward-fund', self.cad, '5')
        RewardFund.objects.create(owner=self.owner, savings_account=self.cad, amount=Money(7, 'CAD'),
                                  date=timezone.make_aware(datetime.datetime(2024, 3, 1)))
        url = reverse('networth-external-fund-home')
        out = self.client.get(url + '?show=out').context['entries']
        self.assertEqual([(e['kind'], e['amount']) for e in out], [('out', Money(5, 'CAD'))])
        old = self.client.get(url + '?year=2024').context
        self.assertEqual(old['year'], 2024)
        self.assertIn(2024, old['years'])
        self.assertEqual([e['amount'] for e in old['entries']], [Money(7, 'CAD')])
        self.assertEqual(self.client.get(url + '?year=1999').context['year'], timezone.localdate().year)

    def test_only_own_money_is_counted(self):
        InjectFund.objects.create(owner=self.other, savings_account=self.theirs, amount=Money(999, 'CAD'))
        context = self.client.get(reverse('networth-external-fund-home')).context
        self.assertEqual(context['entries'], [])
        self.assertEqual(context['usd']['in'], Money(0, 'USD'))

    def test_actions_from_fund_flow_return_there(self):
        flow = reverse('networth-external-fund-home')
        self.assertRedirects(self.move('networth-inject-fund', self.cad, '10'), flow)
        self.assertRedirects(self.move('networth-reward-fund', self.cad, '10'), flow)
        response = self.client.get(reverse('networth-inject-fund', args=[self.cad.pk]) + '?back=flow')
        self.assertEqual(response.context['cancel_url'], flow)
        self.assertRedirects(self.move('networth-inject-fund', self.cad, '10', back=False),
                             reverse('networth-saving-detail', args=[self.cad.pk]))

    def test_rewards_page_shows_take_outs(self):
        self.assertRedirects(self.client.get(reverse('reward-list')),
                             reverse('networth-external-fund-home') + '?show=out')


class TransactionListTest(SavingsTestBase):
    """All transactions: only the user's, by year, type and search, linked to each asset."""

    def setUp(self):
        super().setUp()
        now = timezone.now()
        self.salary = SavingsTransaction.objects.create(user=self.owner, savings=self.cad, amount=Money(50, 'CAD'),
                                                        description='Salary', timestamp=now, transaction_type='CR')
        self.inv = Investment.objects.create(owner=self.owner, holder='Axa', principal=Money(100, 'CAD'), rate=5,
                                             start_date=timezone.localdate(), duration=90, host_country='CA')
        self.put_in = InvestmentTransaction.objects.create(user=self.owner, investment=self.inv, amount=Money(100, 'CAD'),
                                                           timestamp=now - datetime.timedelta(hours=1),
                                                           transaction_type='CR', description='Invested from Scotia')
        SavingsTransaction.objects.create(user=self.other, savings=self.theirs, amount=Money(9, 'CAD'),
                                          description='Theirs', timestamp=now, transaction_type='CR')
        SavingsTransaction.objects.create(user=self.owner, savings=self.ngn, amount=Money(7, 'NGN'),
                                          description='Old', transaction_type='DR',
                                          timestamp=timezone.make_aware(datetime.datetime(2024, 5, 1)))
        self.url = reverse('transaction-list')

    def entries(self, query=''):
        return [row['entry'] for row in self.client.get(self.url + query).context['transactions']]

    def test_this_years_own_entries_newest_first(self):
        self.assertEqual(self.entries(), [self.salary, self.put_in])
        row = self.client.get(self.url).context['transactions'][1]
        self.assertEqual((row['asset'], row['kind'], row['credit'], row['debit']),
                         ('Axa', 'Put in', Money(100, 'CAD'), None))
        self.assertEqual(row['url'], reverse('networth-investment-detail', args=[self.inv.pk]))

    def test_filters(self):
        self.assertEqual(self.entries('?type=investments'), [self.put_in])
        self.assertEqual(self.entries('?q=salary'), [self.salary])
        self.assertEqual(self.entries('?q=axa'), [self.put_in])
        self.assertEqual([e.description for e in self.entries('?year=2024')], ['Old'])
        self.assertEqual(self.entries('?year=1999&type=nope'), [self.salary, self.put_in])
        context = self.client.get(self.url + '?q=salary').context
        self.assertEqual(dict((l.key, c) for l, c in context['counts'])['savings'], 1)
        self.assertEqual(context['total'], 1)

    def test_pages_keep_the_filters(self):
        response = self.client.get(self.url + '?type=savings&q=sal&page=1')
        self.assertEqual(response.context['query'], 'type=savings&q=sal')

    def test_recent_entries_are_the_users_own(self):
        from .views.transactions import recent_entries
        self.assertEqual([r['entry'] for r in recent_entries(self.owner)][:2], [self.salary, self.put_in])
        self.assertNotIn('Theirs', [r['entry'].description for r in recent_entries(self.owner)])

    def test_dashboard_lists_recent_entries(self):
        response = self.client.get(reverse('networth-home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('networth-investment-detail', args=[self.inv.pk]))
        self.assertNotContains(response, 'Theirs')


class InstitutionReportTest(SavingsTestBase):
    """By institution: savings, open investments and stocks per institution, in USD, largest first."""

    def setUp(self):
        super().setUp()
        Investment.objects.create(owner=self.owner, holder=' scotia ', principal=Money(400, 'CAD'), rate=5,
                                  start_date=timezone.localdate(), duration=90, host_country='CA')
        Investment.objects.create(owner=self.owner, holder='Scotia', principal=Money(999, 'CAD'), rate=5,
                                  start_date=timezone.localdate(), duration=90, host_country='CA', is_active=False)
        Stock.objects.create(owner=self.owner, holder='Wealthsimple', units=10, unit_cost=Money(10, 'CAD'),
                             unit_price=Money(14, 'CAD'), host_country='CA')
        Stock.objects.create(owner=self.owner, holder='Wealthsimple', units=5, unit_cost=Money(1, 'CAD'),
                             unit_price=Money(1, 'CAD'), host_country='CA', date_sold=timezone.now())
        self.context = self.client.get(reverse('institution-report')).context

    def by_name(self):
        return {inst['name']: inst for inst in self.context['institutions']}

    def test_groups_holdings_per_institution(self):
        institutions = self.by_name()
        self.assertEqual(sorted(institutions), ['GTB', 'RBC', 'Scotia', 'Wealthsimple'])
        scotia = institutions['Scotia']
        self.assertEqual([i['kind'] for i in scotia['items']], ['Savings', 'Investments'])
        self.assertEqual(scotia['types'][0], ('Savings', Money(Decimal(1000) / Decimal('1.4'), 'USD')))
        self.assertIsNotNone(scotia['next_maturity'])
        self.assertEqual(institutions['Wealthsimple']['usd'], Money(100, 'USD'))
        self.assertNotIn('Theirs', institutions)

    def test_largest_first_with_shares(self):
        institutions = self.context['institutions']
        self.assertEqual(institutions[0]['name'], 'Scotia')
        self.assertEqual(self.context['largest']['name'], 'Scotia')
        self.assertEqual(sum(i['usd'] for i in institutions), self.context['total'])
        self.assertAlmostEqual(float(sum(i['share'] for i in institutions)), 100, delta=0.3)


class NetworthHistoryTest(TestCase):
    """Net worth history: cards, chart range, years and quarters from the daily records."""

    def setUp(self):
        self.owner = make_user()
        self.client.force_login(self.owner)
        self.url = reverse('networth-history')

    def record(self, day, worth, user=None):
        fd = FinancialData.objects.create(
            owner=user or self.owner, worth=Money(worth, 'USD'), savings=Money(worth, 'USD'),
            investment=Money(0, 'USD'), stock=Money(0, 'USD'), business=Money(0, 'USD'),
            fixed_asset=Money(0, 'USD'), liability=Money(0, 'USD'), roi=Money(0, 'USD'),
            daily_roi=Money(0, 'USD'), present_roi=Money(0, 'USD'))
        FinancialData.objects.filter(pk=fd.pk).update(date=timezone.make_aware(datetime.datetime.combine(day, datetime.time(12))))
        return fd

    def test_no_records(self):
        self.assertTrue(self.client.get(self.url).context['no_data'])

    def test_cards_years_and_quarters(self):
        today = timezone.localdate()
        last_year = today.year - 1
        self.record(datetime.date(2024, 6, 1), 1)        # before the history starts
        self.record(datetime.date(last_year, 2, 1), 1000)
        self.record(datetime.date(last_year, 11, 1), 1500)
        self.record(datetime.date(today.year, 1, 2), 1200)
        self.record(today, 1100)
        self.record(today, 99999, user=make_user('other@example.com'))
        context = self.client.get(self.url).context
        self.assertEqual(context['latest'].worth, Money(1100, 'USD'))
        self.assertEqual(context['peak'].worth, Money(1500, 'USD'))
        self.assertEqual(context['below_peak'], Money(-400, 'USD'))
        self.assertEqual(context['period']['change'], Money(100, 'USD'))
        self.assertEqual(context['period']['pct'], Decimal('10.0'))
        years = {y['year']: y for y in context['by_year']}
        self.assertEqual(sorted(years), [last_year, today.year])
        self.assertEqual(years[last_year]['change'], Money(500, 'USD'))
        self.assertEqual(years[today.year]['change'], Money(-100, 'USD'))
        self.assertTrue(years[today.year]['partial'])
        self.assertEqual(context['by_quarter'][-1]['label'], f'Q1 {last_year}')
        self.assertEqual(context['record_count'], 4)

        ytd = self.client.get(self.url + '?range=ytd').context
        self.assertEqual(ytd['chart_data']['worths'], [1200.0, 1100.0])
        self.assertEqual(ytd['period']['change'], Money(-100, 'USD'))
        self.assertEqual(ytd['low'].worth, Money(1100, 'USD'))
        self.assertEqual(self.client.get(self.url + '?range=bogus').context['chosen'], 'all')


PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32


class InfoDeskTest(TestCase):
    """InfoDesk: own notes only, by urgency, with attachments kept in the database."""

    def setUp(self):
        self.owner = make_user()
        self.other = make_user('other@example.com')
        self.client.force_login(self.owner)
        self.list_url = reverse('infodesk-list')

    def note(self, title, user=None, **fields):
        return InfoNote.objects.create(owner=user or self.owner, title=title, content='x', **fields)

    def upload(self, data=PNG, name='receipt.png'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(name, data)

    def test_open_notes_most_urgent_first_and_only_mine(self):
        low = self.note('Low', priority='low')
        high = self.note('High', priority='high')
        medium = self.note('Medium', priority='medium')
        self.note('Done', status='resolved', resolved_at=timezone.now())
        self.note('Theirs', user=self.other, priority='high')
        context = self.client.get(self.list_url).context
        self.assertEqual(list(context['notes']), [high, medium, low])
        self.assertEqual(context['open_count'], 3)
        resolved = self.client.get(self.list_url + '?show=resolved').context['notes']
        self.assertEqual([n.title for n in resolved], ['Done'])
        self.assertEqual([n.title for n in self.client.get(self.list_url + '?show=all&q=med').context['notes']],
                         ['Medium'])

    def test_create_with_attachment_and_view_it(self):
        response = self.client.post(reverse('infodesk-create'), {
            'title': 'Call the bank', 'content': 'About the GIC', 'priority': 'high', 'category': 'savings',
            'status': 'pending', 'upload': self.upload()})
        self.assertRedirects(response, self.list_url)
        note = InfoNote.objects.get(title='Call the bank')
        self.assertEqual((note.owner, note.attachment_name, note.attachment_type), (self.owner, 'receipt.png', 'image/png'))
        file = self.client.get(reverse('infodesk-attachment', args=[note.pk]))
        self.assertEqual((file['Content-Type'], file.content), ('image/png', PNG))
        self.assertEqual(file['X-Content-Type-Options'], 'nosniff')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse('infodesk-attachment', args=[note.pk])).status_code, 404)

    def test_rejects_other_files_and_shows_form_errors(self):
        response = self.client.post(reverse('infodesk-create'), {
            'title': 'Bad', 'content': 'x', 'priority': 'low', 'category': 'other', 'status': 'pending',
            'upload': self.upload(b'<html><script>alert(1)</script>', 'evil.png')})
        self.assertEqual(response.status_code, 200)
        self.assertIn('upload', response.context['form'].errors)
        self.assertFalse(InfoNote.objects.filter(title='Bad').exists())
        self.assertEqual(self.client.get(reverse('infodesk-create')).status_code, 200)

    def test_resolve_start_edit_and_remove_attachment(self):
        note = self.note('Review', attachment_name='a.png', attachment_type='image/png', attachment_data=PNG)
        self.client.post(reverse('infodesk-start', args=[note.pk]), {'next': 'https://evil.example/'})
        note.refresh_from_db()
        self.assertEqual(note.status, 'in_progress')
        response = self.client.post(reverse('infodesk-edit', args=[note.pk]), {
            'title': 'Review', 'content': 'x', 'priority': 'low', 'category': 'review', 'status': 'in_progress',
            'remove_attachment': 'on'})
        self.assertRedirects(response, self.list_url)
        note.refresh_from_db()
        self.assertEqual((note.attachment_name, note.attachment_data), ('', None))
        self.client.post(reverse('infodesk-resolve', args=[note.pk]), {'resolution_note': 'Done it'})
        note.refresh_from_db()
        self.assertEqual((note.status, note.resolution_note), ('resolved', 'Done it'))
        self.assertIsNotNone(note.resolved_at)

    def test_other_users_notes_are_not_found(self):
        theirs = self.note('Theirs', user=self.other)
        for name in ('infodesk-edit', 'infodesk-resolve', 'infodesk-attachment'):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name, args=[theirs.pk])).status_code, 404)
        for name in ('infodesk-start', 'infodesk-delete'):
            with self.subTest(page=name):
                self.assertEqual(self.client.post(reverse(name, args=[theirs.pk])).status_code, 404)
        self.assertTrue(InfoNote.objects.filter(pk=theirs.pk, status='pending').exists())


class ForecastTest(TestCase):
    """Forecast: one projection for page, PDF and email; rates from the query or defaults."""

    def setUp(self):
        seed_exchange_rates()
        self.owner = make_user()
        self.client.force_login(self.owner)
        fd = FinancialData.objects.create(
            owner=self.owner, worth=Money(1500, 'USD'), savings=Money(500, 'USD'), investment=Money(1000, 'USD'),
            stock=Money(200, 'USD'), business=Money(0, 'USD'), fixed_asset=Money(0, 'USD'),
            liability=Money(200, 'USD'), roi=Money(0, 'USD'), daily_roi=Money(0, 'USD'), present_roi=Money(0, 'USD'))
        self.fd = fd
        # Open investments: 140 CAD at 10% (100 USD) and 1,500 NGN at 30% (1 USD): weighted ~10.2%
        Investment.objects.create(owner=self.owner, holder='Big', principal=Money(140, 'CAD'), rate=10,
                                  start_date=timezone.localdate(), duration=365, host_country='CA')
        Investment.objects.create(owner=self.owner, holder='Small', principal=Money(1500, 'NGN'), rate=30,
                                  start_date=timezone.localdate(), duration=365, host_country='NG')
        self.url = reverse('networth-forecast')

    def test_investment_rate_is_weighted_by_size(self):
        from .projection import investment_rate
        from .tools import usd_rates
        self.assertAlmostEqual(investment_rate(self.owner, usd_rates()), 10.2, places=1)

    def test_projection(self):
        from .projection import forecast
        data = forecast(self.owner, {'months': '12', 'rate_inv': '10', 'rate_stock': '0'})
        self.assertAlmostEqual(data['projected']['investment'], 1100)
        self.assertAlmostEqual(data['projected']['stock'], 200)     # 0% is 0%, not a default
        self.assertAlmostEqual(data['projected']['networth'], 500 + 1100 + 200 - 200)
        self.assertAlmostEqual(data['projected']['gain'], 100)
        self.assertEqual(data['projected']['gain_pct'], 6.7)
        self.assertAlmostEqual(data['changes']['investment'], 100)
        self.assertEqual(data['milestones'][-1]['months'], 12)
        self.assertEqual(len(data['chart']['projected']), 13)

    def test_page_uses_query_and_reports_bad_values(self):
        context = self.client.get(self.url + '?period=2&unit=years&rate_stock=50').context
        self.assertEqual(context['assumptions'].months, 24)
        self.assertEqual(context['assumptions'].rate_stock, 50)
        response = self.client.get(self.url + '?period=0&rate_biz=abc')
        self.assertEqual(response.context['assumptions'].months, 12)
        self.assertEqual(len(response.context['errors']), 2)
        self.assertContains(response, 'The period must be')

    def test_no_record(self):
        FinancialData.objects.all().delete()
        self.assertTrue(self.client.get(self.url).context['no_data'])

    def test_pdf_and_email_use_the_same_assumptions(self):
        response = self.client.get(reverse('forecast-pdf') + '?months=6&rate_inv=5')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(self.client.get(reverse('forecast-email')).status_code, 405)
        from django.core import mail
        response = self.client.post(reverse('forecast-email'), {'months': '6', 'rate_inv': '5'})
        self.assertRedirects(response, self.url + '?months=6&rate_inv=5.0&rate_stock=20.0&rate_biz=20.0&rate_fa=20.0',
                             fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('6-month', mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].attachments[0][2], 'application/pdf')
