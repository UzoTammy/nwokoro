"""Per-user asset locations (networth/locations.py and the Preferences page)."""
import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from djmoney.money import Money

from account.models import Preference
from .locations import add_location, location_choices, location_usage, remove_location
from .models import Business, ExchangeRate, Saving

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
        for name in ('networth-business-detail', 'networth-business-liquidate',
                     'networth-business-re-capitalize'):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[self.business.pk]))
                self.assertEqual(response.status_code, 200)

    def test_savings_dropdowns_offer_only_the_users_accounts(self):
        for name in ('networth-business-liquidate', 'networth-business-re-capitalize'):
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
