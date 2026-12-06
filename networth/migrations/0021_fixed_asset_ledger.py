from django.db import migrations, models
import django.db.models.deletion


def backfill(apps, schema_editor):
    """Existing entries: a CR was the purchase; anything else (none expected) is kept as a
    revaluation so it still moves the value the same way. Tenancies get `paid_until` from
    the old rule, where the period start (`date`) moved on with each collection."""
    import calendar

    FixedAssetTransaction = apps.get_model('networth', 'FixedAssetTransaction')
    FixedAssetTransaction.objects.filter(transaction_type='CR').update(kind='PURCHASE')
    FixedAssetTransaction.objects.exclude(transaction_type='CR').update(kind='REVALUE')

    Rent = apps.get_model('networth', 'Rent')
    for rent in Rent.objects.filter(paid_until__isnull=True):
        months = rent.duration * (12 if rent.period == 'Y' else 1)
        index = rent.date.month - 1 + months
        year, month = rent.date.year + index // 12, index % 12 + 1
        rent.paid_until = rent.date.replace(year=year, month=month,
                                            day=min(rent.date.day, calendar.monthrange(year, month)[1]))
        rent.save(update_fields=['paid_until'])


class Migration(migrations.Migration):

    dependencies = [
        ('networth', '0020_business_transaction_reversal'),
    ]

    operations = [
        migrations.AddField(
            model_name='rent',
            name='paid_until',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='rent',
            name='period',
            field=models.CharField(choices=[('M', 'Months'), ('Y', 'Years')], max_length=5),
        ),
        migrations.AlterField(
            model_name='fixedasset',
            name='description',
            field=models.CharField(blank=True, default='', max_length=250),
        ),
        migrations.AddField(
            model_name='fixedassettransaction',
            name='kind',
            field=models.CharField(choices=[('PURCHASE', 'Purchase'), ('IMPROVE', 'Improvement'),
                                            ('REVALUE', 'Revaluation'), ('RENT', 'Rent'),
                                            ('EXPENSE', 'Expense'), ('SALE', 'Sale')],
                                   default='PURCHASE', max_length=10),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='fixedassettransaction',
            name='savings_entry',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='fixed_asset_entry', to='networth.savingstransaction'),
        ),
        migrations.AddField(
            model_name='fixedassettransaction',
            name='reverses',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='reversed_by', to='networth.fixedassettransaction'),
        ),
        migrations.AddField(
            model_name='fixedassettransaction',
            name='rent',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='payments', to='networth.rent'),
        ),
        migrations.AddField(
            model_name='fixedassettransaction',
            name='period_start',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
