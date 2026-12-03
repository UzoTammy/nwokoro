"""
Per-user asset locations.

A location is where an asset is held (stored as a 2-letter code in each model's
`host_country`). It is independent of the asset's currency: an investment in
Ghana can be in USD, NGN, CAD or anything else.

Each user's list lives in `Preference.locations` and is edited on the Networth
Preferences page. Views that show an asset form use `LocationChoicesMixin` so the
"Host country" field offers that list and rejects anything else.
"""
import re

from django import forms

from account.models import Preference

CODE_RE = re.compile(r'^[A-Z]{2}$')


def get_locations(user):
    pref, _ = Preference.objects.get_or_create(user=user)
    return pref.locations


def location_choices(user, current=None):
    """(code, label) choices for the user's locations, keeping `current` selectable
    even if it was removed from the list, so older assets can still be edited."""
    locations = get_locations(user)
    choices = [(loc['code'], f"{loc['name']} ({loc['code']})") for loc in locations]
    if current and current not in {loc['code'] for loc in locations}:
        choices.append((current, current))
    return choices


def add_location(user, code, name):
    """Add a location. Returns an error message, or None on success."""
    code, name = (code or '').strip().upper(), (name or '').strip()
    if not CODE_RE.match(code):
        return 'Use a 2-letter country code, e.g. GH.'
    if not name or len(name) > 50:
        return 'Enter a name of up to 50 characters.'
    pref, _ = Preference.objects.get_or_create(user=user)
    if any(loc['code'] == code for loc in pref.locations):
        return f'{code} is already in your list.'
    pref.locations = sorted(pref.locations + [{'code': code, 'name': name}],
                            key=lambda loc: loc['name'])
    pref.save(update_fields=['locations'])
    return None


def remove_location(user, code):
    """Remove a location from the list. Assets already using it keep their location.
    Returns an error message, or None on success."""
    pref, _ = Preference.objects.get_or_create(user=user)
    remaining = [loc for loc in pref.locations if loc['code'] != code]
    if len(remaining) == len(pref.locations):
        return f'{code} is not in your list.'
    if not remaining:
        return 'Keep at least one location.'
    pref.locations = remaining
    pref.save(update_fields=['locations'])
    return None


class LocationChoicesMixin:
    """For Create/Update/FormViews whose form has a `host_country` field."""

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if 'host_country' in form.fields:
            instance = getattr(form, 'instance', None)
            current = instance.host_country if instance is not None and instance.pk else None
            form.fields['host_country'] = forms.ChoiceField(
                label='Location',
                choices=location_choices(self.request.user, current),
                help_text='Add locations on the Networth Preferences page.',
            )
        return form
