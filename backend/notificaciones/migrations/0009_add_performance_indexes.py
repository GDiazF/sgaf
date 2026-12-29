from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notificaciones', '0008_merge_20260831_1037'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='notificacion',
            index=models.Index(fields=['usuario', 'leida', '-fecha_creacion'], name='notif_usr_leida_fec_idx'),
        ),
    ]
