from django.db import migrations, models
import django.db.models.deletion


def backfill(apps, schema_editor):
    """Existing entries: DR was the borrowing, CR a repayment. Then each loan's ledger is
    made to add up to what is still owed: the gap is normally the interest agreed at the
    start, which used to be left out of the ledger. Loans with nothing owed are settled."""
    BorrowedFund = apps.get_model('networth', 'BorrowedFund')
    Entry = apps.get_model('networth', 'BorrowedFundTransaction')
    Entry.objects.filter(transaction_type='DR').update(kind='BORROW')
    Entry.objects.exclude(transaction_type='DR').update(kind='REPAY')

    for loan in BorrowedFund.objects.all():
        owed = sum((e.amount.amount if e.transaction_type == 'DR' else -e.amount.amount)
                   for e in Entry.objects.filter(borrowed_fund=loan))
        gap = loan.settlement_amount.amount - owed
        if gap:
            Entry.objects.create(
                user_id=loan.owner_id, borrowed_fund=loan, amount=abs(gap),
                amount_currency=loan.settlement_amount_currency, timestamp=loan.date,
                transaction_type='DR' if gap > 0 else 'CR', kind='CHARGE' if gap > 0 else 'FORGIVE',
                description='Interest agreed at the start' if gap > 0 else 'Adjustment to match the balance owed')
        if loan.settlement_amount.amount <= 0 and loan.is_active:
            loan.is_active = False
            loan.save(update_fields=['is_active'])


class Migration(migrations.Migration):

    dependencies = [
        ('networth', '0021_fixed_asset_ledger'),
    ]

    operations = [
        migrations.AddField(
            model_name='borrowedfundtransaction',
            name='kind',
            field=models.CharField(choices=[('BORROW', 'Borrowed'), ('TOPUP', 'Further borrowing'),
                                            ('REPAY', 'Repayment'), ('CHARGE', 'Interest / charge'),
                                            ('FORGIVE', 'Forgiven')],
                                   default='BORROW', max_length=10),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='borrowedfundtransaction',
            name='savings_entry',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='borrowed_fund_entry', to='networth.savingstransaction'),
        ),
        migrations.AddField(
            model_name='borrowedfundtransaction',
            name='reverses',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='reversed_by', to='networth.borrowedfundtransaction'),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
