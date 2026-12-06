"""
Count the interest of investments rolled over before the rollover fix as earnings.

Rollovers used to add a CR entry to the old investment and none to the new one. Reports
count an investment's earnings from the DR entry that closes it (DR amount - principal),
so that interest was never counted. For each such rollover this command:

  1. turns the old investment's rollover CR into a DR of principal + interest, keeping its
     date, so the interest counts in the year the rollover happened;
  2. gives the new term an opening CR of its principal, if it has none.

The interest is the reinvested amount less the principal ("Principal and interest
reinvested"), or the matching savings entry when it was paid out ("Interest from ...").

Dry run by default; pass --fix to apply.
"""
from django.core.management.base import BaseCommand
from django.db import transaction as db_transaction
from django.utils import timezone

from networth.models import Investment, InvestmentTransaction, SavingsTransaction

REINVESTED = 'Principal and interest reinvested'
PAID_OUT = 'Interest from '


class Command(BaseCommand):
    help = "Count the interest of investments rolled over before the fix as earnings"

    def add_arguments(self, parser):
        parser.add_argument('--fix', action='store_true', help='Apply the changes (default: dry run)')

    def handle(self, *args, **options):
        fix = options['fix']
        entries = (InvestmentTransaction.objects
                   .filter(transaction_type='CR', investment__is_active=False)
                   .exclude(investment__investment_transactions__transaction_type='DR')
                   .select_related('investment', 'user').order_by('timestamp'))
        rollovers = [e for e in entries if e.description == REINVESTED or e.description.startswith(PAID_OUT)]
        if not rollovers:
            self.stdout.write(self.style.SUCCESS('No old rollovers to fix.'))
            return

        fixed, skipped = 0, 0
        for entry in rollovers:
            inv = entry.investment
            day = timezone.localtime(entry.timestamp).date()
            if entry.description == REINVESTED:
                interest = entry.amount - inv.principal
                new_principal = entry.amount
                how = 'reinvested'
            else:
                payout = SavingsTransaction.objects.filter(
                    user=entry.user, description=entry.description, timestamp=entry.timestamp,
                    transaction_type='CR').first()
                if payout is None:
                    self.stdout.write(self.style.WARNING(
                        f'Investment {inv.pk} ({inv.holder}, {inv.principal}, from {inv.start_date}): '
                        f'no savings entry with its interest; skipped.'))
                    skipped += 1
                    continue
                interest = payout.amount
                new_principal = inv.principal
                how = f'paid into {payout.savings.holder}'

            successor = (Investment.objects.filter(owner=inv.owner, holder=inv.holder, start_date=day,
                                                   principal=new_principal)
                         .exclude(pk=inv.pk).first())
            successor_needs_cr = successor is not None and not successor.investment_transactions.filter(
                transaction_type='CR').exclude(description=REINVESTED).exclude(
                description__startswith=PAID_OUT).exists()

            self.stdout.write(
                f'Investment {inv.pk} ({inv.holder}, {inv.principal}, from {inv.start_date}) rolled over on {day}: '
                f'interest {interest} {how}. '
                + (f'New term: investment {successor.pk}'
                   + (', needs its opening entry.' if successor_needs_cr else ', has its opening entry.')
                   if successor else 'New term not found; only the closing entry is fixed.'))

            if interest.amount < 0:
                self.stdout.write(self.style.WARNING('  Negative interest; skipped.'))
                skipped += 1
                continue
            if fix:
                with db_transaction.atomic():
                    entry.transaction_type = 'DR'
                    entry.amount = inv.principal + interest
                    entry.description = f'Rolled over on {day}: principal and {interest} interest'
                    entry.save()
                    if successor_needs_cr:
                        InvestmentTransaction.objects.create(
                            user=inv.owner, investment=successor, amount=successor.principal,
                            timestamp=entry.timestamp, transaction_type='CR',
                            description=f'Rolled over from the term that started {inv.start_date}')
            fixed += 1

        verb = 'Fixed' if fix else 'Would fix'
        self.stdout.write(self.style.SUCCESS(f'{verb} {fixed} rollover(s); skipped {skipped}.'))
        if not fix:
            self.stdout.write('Run with --fix to apply.')
