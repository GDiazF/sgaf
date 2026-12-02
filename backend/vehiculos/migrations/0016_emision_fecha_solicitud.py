import django.utils.timezone
from django.db import migrations, models


def backfill_fecha_solicitud(apps, schema_editor):
    Emision = apps.get_model('vehiculos', 'EmisionDocumentoVehiculo')
    for emision in Emision.objects.filter(fecha_solicitud__isnull=True).iterator():
        fallback = emision.emitido_en.date() if emision.emitido_en else django.utils.timezone.localdate()
        meta = emision.meta or {}
        raw = str(meta.get('fecha_solicitud') or meta.get('solicitud_fecha') or '').strip()
        parsed = None
        for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y'):
            try:
                from datetime import datetime

                parsed = datetime.strptime(raw, fmt).date()
                break
            except (TypeError, ValueError):
                continue
        emision.fecha_solicitud = parsed or fallback
        emision.save(update_fields=['fecha_solicitud'])


class Migration(migrations.Migration):

    dependencies = [
        ('vehiculos', '0015_emision_pdf_archivo'),
    ]

    operations = [
        migrations.AddField(
            model_name='emisiondocumentovehiculo',
            name='fecha_solicitud',
            field=models.DateField(
                blank=True,
                null=True,
                verbose_name='Fecha de la solicitud',
                help_text='Fecha que va impresa en el acta (variable solicitud_fecha).',
            ),
        ),
        migrations.RunPython(backfill_fecha_solicitud, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='emisiondocumentovehiculo',
            name='fecha_solicitud',
            field=models.DateField(
                default=django.utils.timezone.localdate,
                verbose_name='Fecha de la solicitud',
                help_text='Fecha que va impresa en el acta (variable solicitud_fecha).',
            ),
        ),
    ]
