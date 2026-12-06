from django.db import migrations, models


def backfill_kind(apps, schema_editor):
    """Label existing business entries. Until now only liquidation wrote a DR; CR entries
    came from funding (initial or recapitalization) or plow back."""
    BusinessTransaction = apps.get_model('networth', 'BusinessTransaction')
    BusinessTransaction.objects.filter(transaction_type='DR').update(kind='LIQUIDATE')
    credits = BusinessTransaction.objects.filter(transaction_type='CR')
    credits.filter(description__startswith='Plow back').update(kind='PLOWBACK')
    credits.filter(kind='').update(kind='FUND')


class Migration(migrations.Migration):

    dependencies = [
        ('networth', '0017_seed_risk_parameters'),
    ]

    operations = [
        migrations.AddField(
            model_name='businesstransaction',
            name='kind',
            field=models.CharField(
                choices=[('FUND', 'Funding'), ('INJECT', 'Capital injection'), ('WITHDRAW', 'Capital withdrawal'),
                         ('REVALUE', 'Revaluation'), ('PLOWBACK', 'Plow back'),
                         ('DIVIDEND', 'Profit distribution'), ('LIQUIDATE', 'Liquidation')],
                default='', max_length=10),
            preserve_default=False,
        ),
        migrations.RunPython(backfill_kind, migrations.RunPython.noop),
    ]
