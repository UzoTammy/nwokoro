from django.db import migrations, models
import django.db.models.deletion


def backfill(apps, schema_editor):
    """Existing entries: a CR was the purchase of the holding (its units at its cost); a DR
    (none expected) is kept as a sale."""
    Entry = apps.get_model('networth', 'StockTransaction')
    for entry in Entry.objects.select_related('stock'):
        if entry.transaction_type == 'CR':
            entry.kind = 'BUY'
            entry.units = entry.stock.units
            entry.unit_price = entry.stock.unit_cost.amount
        else:
            entry.kind = 'SELL'
        entry.save(update_fields=['kind', 'units', 'unit_price'])


class Migration(migrations.Migration):

    dependencies = [
        ('networth', '0022_borrowed_fund_ledger'),
    ]

    operations = [
        migrations.AlterField(
            model_name='stock',
            name='date_sold',
            field=models.DateTimeField(blank=True, default=None, null=True),
        ),
        migrations.AlterField(
            model_name='stock',
            name='description',
            field=models.CharField(blank=True, default='', max_length=250),
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='kind',
            field=models.CharField(choices=[('BUY', 'Purchase'), ('SELL', 'Sale'), ('PRICE', 'Price update'),
                                            ('DIVIDEND', 'Dividend')], default='BUY', max_length=10),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='units',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='unit_price',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='prior_unit_cost',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='prior_unit_price',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='savings_entry',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='stock_entry', to='networth.savingstransaction'),
        ),
        migrations.AddField(
            model_name='stocktransaction',
            name='reverses',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='reversed_by', to='networth.stocktransaction'),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
