"""Per-user asset locations (networth/locations.py and the Preferences page)."""
import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from account.models import Preference
from .locations import add_location, location_choices, remove_location

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def make_user(email='owner@example.com'):
    return get_user_model().objects.create_superuser(
        email=email, username=email.split('@')[0], date_of_birth=datetime.date(1980, 1, 1),
        password='a-strong-test-password')


def codes(user):
    return [loc['code'] for loc in Preference.objects.get_or_create(user=user)[0].locations]


class LocationHelpersTest(TestCase):

    def setUp(self):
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
        self.user = make_user()
        self.client.force_login(self.user)

    def test_preferences_page_adds_and_removes_locations(self):
        url = '/networth/preference/'
        self.client.post(url, {'location_action': 'add', 'code': 'GH', 'name': 'Ghana'})
        self.assertIn('GH', codes(self.user))
        self.assertContains(self.client.get(url), 'Ghana')

        self.client.post(url, {'location_action': 'remove', 'code': 'GH'})
        self.assertNotIn('GH', codes(self.user))

    def test_asset_form_offers_the_users_locations(self):
        add_location(self.user, 'GH', 'Ghana')
        response = self.client.get('/networth/saving/create/')
        self.assertContains(response, 'Ghana (GH)')
