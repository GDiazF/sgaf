from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('solicitudes_reservas', '0019_alter_solicitudreserva_options'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='bloqueohorario',
            index=models.Index(fields=['fecha_inicio', 'fecha_fin'], name='bloq_fecha_ini_fin_idx'),
        ),
        migrations.AddIndex(
            model_name='solicitudreserva',
            index=models.Index(fields=['-fecha_inicio'], name='res_fecha_ini_desc_idx'),
        ),
        migrations.AddIndex(
            model_name='solicitudreserva',
            index=models.Index(fields=['estado', 'fecha_inicio'], name='res_estado_ini_idx'),
        ),
        migrations.AddIndex(
            model_name='solicitudreserva',
            index=models.Index(fields=['estado', 'fecha_fin'], name='res_estado_fin_idx'),
        ),
        migrations.AddIndex(
            model_name='solicitudreserva',
            index=models.Index(fields=['recurso', 'fecha_inicio', 'fecha_fin'], name='res_rec_ini_fin_idx'),
        ),
    ]
