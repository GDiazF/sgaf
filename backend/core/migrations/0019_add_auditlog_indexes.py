from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0018_auditlog_changes'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='auditlog',
            index=models.Index(fields=['-timestamp'], name='auditlog_ts_desc_idx'),
        ),
        migrations.AddIndex(
            model_name='auditlog',
            index=models.Index(fields=['model_name', '-timestamp'], name='auditlog_model_ts_idx'),
        ),
    ]
