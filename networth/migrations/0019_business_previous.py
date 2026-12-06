import datetime

from django.db import migrations, models
import django.db.models.deletion

PREFIX = 'Re-capitalized from '


def link_past_recapitalizations(apps, schema_editor):
    """Re-capitalizing used to describe the new year's business as
    'Re-capitalized from <name> of <YYYY-MM-DD>'. Use that to link it to the year before."""
    Business = apps.get_model('networth', 'Business')
    for business in Business.objects.filter(description__startswith=PREFIX, previous__isnull=True):
        name, _, start = business.description[len(PREFIX):].rpartition(' of ')
        try:
            start = datetime.date.fromisoformat(start)
        except ValueError:
            continue
        candidates = (Business.objects.filter(owner_id=business.owner_id, name=name, date=start)
                      .exclude(pk=business.pk).filter(next_year__isnull=True))
        if candidates.count() == 1:
            business.previous = candidates.get()
            business.save(update_fields=['previous'])


class Migration(migrations.Migration):

    dependencies = [
        ('networth', '0018_business_transaction_kind'),
    ]

    operations = [
        migrations.AddField(
            model_name='business',
            name='previous',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='next_year', to='networth.business'),
        ),
        migrations.RunPython(link_past_recapitalizations, migrations.RunPython.noop),
    ]
