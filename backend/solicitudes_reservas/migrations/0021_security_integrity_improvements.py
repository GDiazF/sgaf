from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('solicitudes_reservas', '0020_add_performance_indexes'),
    ]

    operations = [
        migrations.AlterField(
            model_name='solicitudreserva',
            name='recurso',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='solicitudes',
                to='solicitudes_reservas.recursoreservable',
            ),
        ),
        migrations.AlterField(
            model_name='solicitudreserva',
            name='solicitante',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='reservas_solicitadas',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name='solicitudreserva',
            name='codigo_reserva',
            field=models.CharField(
                blank=True,
                max_length=16,
                null=True,
                unique=True,
                verbose_name='Código de Reserva',
            ),
        ),
        migrations.AddField(
            model_name='solicitudreserva',
            name='recordatorio_enviado_at',
            field=models.DateTimeField(
                blank=True,
                null=True,
                verbose_name='Recordatorio enviado',
            ),
        ),
        migrations.AddConstraint(
            model_name='recursoreservable',
            constraint=models.CheckConstraint(
                condition=models.Q(('capacidad__gt', 0)),
                name='rec_capacidad_gt_0',
            ),
        ),
        migrations.AddConstraint(
            model_name='bloqueohorario',
            constraint=models.CheckConstraint(
                condition=models.Q(('hora_fin__gt', models.F('hora_inicio'))),
                name='bloq_hora_fin_gt_ini',
            ),
        ),
        migrations.AddConstraint(
            model_name='solicitudreserva',
            constraint=models.CheckConstraint(
                condition=models.Q(('fecha_fin__gt', models.F('fecha_inicio'))),
                name='res_fecha_fin_gt_ini',
            ),
        ),
    ]
