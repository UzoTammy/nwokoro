from django.db import migrations, models

import account.models


class Migration(migrations.Migration):

    dependencies = [
        ('account', '0008_preference_forecast_email_fields'),
    ]

    operations = [
        migrations.AddField(
            model_name='preference',
            name='locations',
            field=models.JSONField(default=account.models.default_locations),
        ),
    ]
