from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('networth', '0019_business_previous'),
    ]

    operations = [
        migrations.AddField(
            model_name='businesstransaction',
            name='savings_entry',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='business_entry', to='networth.savingstransaction'),
        ),
        migrations.AddField(
            model_name='businesstransaction',
            name='reverses',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                       related_name='reversed_by', to='networth.businesstransaction'),
        ),
    ]
