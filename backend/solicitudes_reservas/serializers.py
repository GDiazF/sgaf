from datetime import time, timedelta
from django.conf import settings
from django.utils import timezone
from rest_framework import serializers
from .models import RecursoReservable, SolicitudReserva, BloqueoHorario, ReservaSetting


class RecursoReservableSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecursoReservable
        fields = '__all__'


class SolicitudReservaSerializer(serializers.ModelSerializer):
    recurso_nombre = serializers.ReadOnlyField(source='recurso.nombre')
    solicitante_email = serializers.SerializerMethodField()

    class Meta:
        model = SolicitudReserva
        fields = [
            'id', 'recurso', 'recurso_nombre', 'solicitante', 'solicitante_email',
            'titulo', 'descripcion', 'nombre_funcionario', 'email_contacto',
            'fecha_inicio', 'fecha_fin', 'estado', 'codigo_reserva',
            'aprobado_por', 'fecha_aprobacion', 'motivo_rechazo',
            'created_at', 'updated_at',
        ]
        # estado es siempre read-only para evitar bypass de aprobación (RES-SEC-004)
        read_only_fields = [
            'solicitante', 'estado', 'aprobado_por', 'fecha_aprobacion',
            'created_at', 'updated_at', 'codigo_reserva',
        ]

    def _can_see_sensitive_fields(self, obj) -> bool:
        if self.context.get('include_codigo_reserva'):
            return True
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        if (
            user.is_superuser
            or user.has_perm('solicitudes_reservas.can_approve_reserva')
            or user.has_perm('solicitudes_reservas.can_view_logs')
        ):
            return True
        return obj.solicitante_id == user.pk

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # Ocultar código secreto y correo ajeno en listados autenticados (RES-SEC-003)
        if not self._can_see_sensitive_fields(instance):
            data.pop('codigo_reserva', None)
            data.pop('email_contacto', None)
        return data

    def get_solicitante_email(self, obj):
        if obj.solicitante:
            nombre = f"{obj.solicitante.first_name} {obj.solicitante.last_name}".strip()
            return nombre or obj.solicitante.username
        if self._can_see_sensitive_fields(obj):
            return obj.email_contacto or 'Público (Sin sesión)'
        return 'Público (Sin sesión)'

    def validate_recurso(self, value):
        if not value.activo:
            raise serializers.ValidationError(f'El recurso "{value.nombre}" está desactivado.')
        return value

    def validate(self, data):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        is_auth = bool(user and user.is_authenticated)
        can_bypass = is_auth and (
            user.is_superuser or user.has_perm('solicitudes_reservas.can_bypass_antelacion')
        )

        # Completar valores desde instance en PATCH parcial (RES-API-002)
        fi = data.get('fecha_inicio', getattr(self.instance, 'fecha_inicio', None))
        ff = data.get('fecha_fin', getattr(self.instance, 'fecha_fin', None))
        recurso = data.get('recurso', getattr(self.instance, 'recurso', None))

        # Correo obligatorio y dominio institucional para alta anónima (RES-SEC-007)
        if not is_auth and self.instance is None:
            email = (data.get('email_contacto') or '').strip().lower()
            if not email:
                raise serializers.ValidationError(
                    {'email_contacto': 'El correo electrónico de contacto es obligatorio.'}
                )
            required_domain = (getattr(settings, 'RESERVAS_PUBLIC_EMAIL_DOMAIN', 'slepiquique.cl') or '').strip().lower()
            if required_domain and not email.endswith(f'@{required_domain}'):
                raise serializers.ValidationError(
                    {'email_contacto': f'Debe utilizar un correo institucional (@{required_domain}).'}
                )
            data['email_contacto'] = email

        if fi and ff and ff <= fi:
            raise serializers.ValidationError(
                {'fecha_fin': 'La hora de término debe ser posterior a la de inicio.'}
            )

        now = timezone.now()
        now_local = timezone.localtime(now)

        # El término no puede quedar en el pasado
        if ff and ff <= now:
            raise serializers.ValidationError(
                {'fecha_fin': 'La hora de término debe ser posterior a la hora actual.'}
            )

        setting = ReservaSetting.objects.first()
        h_inicio_limite = setting.hora_inicio if setting else time(7, 0)
        h_fin_limite = setting.hora_fin if setting else time(18, 0)

        if fi and ff:
            fi_local = timezone.localtime(fi) if timezone.is_aware(fi) else fi
            ff_local = timezone.localtime(ff) if timezone.is_aware(ff) else ff

            # Evitar reservas que crucen medianoche (RES-DAT-005)
            if fi_local.date() != ff_local.date():
                raise serializers.ValidationError(
                    {'fecha_fin': 'La reserva debe comenzar y terminar el mismo día.'}
                )

            # Validar antelación unificada: primer día válido = hoy + x_dias (RES-DAT-001)
            x_dias = recurso.dias_antelacion if recurso and not can_bypass else 0
            fecha_minima = now_local.date() + timedelta(days=x_dias)

            if fi_local.date() < fecha_minima:
                if x_dias == 0:
                    raise serializers.ValidationError(
                        {'fecha_inicio': 'No se pueden realizar reservas para días anteriores a hoy.'}
                    )
                raise serializers.ValidationError(
                    {
                        'fecha_inicio': (
                            f'Este recurso requiere una antelación de {x_dias} días. '
                            f'No se pueden realizar reservas para antes del {fecha_minima.strftime("%d/%m/%Y")}.'
                        )
                    }
                )

            if x_dias == 0 and not can_bypass and fi_local.date() == now_local.date():
                limite_hora = now_local.replace(minute=0, second=0, microsecond=0)
                if fi_local < limite_hora:
                    raise serializers.ValidationError(
                        {'fecha_inicio': 'No se pueden realizar reservas para un horario anterior al inicio de la hora actual.'}
                    )

            # Jornada global (inicio y fin) si no tiene bypass (RES-DAT-005)
            if not can_bypass:
                if fi_local.time() < h_inicio_limite:
                    raise serializers.ValidationError(
                        {'fecha_inicio': f'Las reservas no pueden iniciar antes de las {h_inicio_limite.strftime("%H:%M")} hrs.'}
                    )
                if ff_local.time() > h_fin_limite:
                    raise serializers.ValidationError(
                        {'fecha_fin': f'Las reservas no pueden terminar después de las {h_fin_limite.strftime("%H:%M")} hrs.'}
                    )

            if recurso:
                # Validar contra reservas aprobadas (siempre, incluso con bypass)
                qs = SolicitudReserva.objects.filter(
                    recurso=recurso,
                    estado='APROBADA',
                    fecha_inicio__lt=ff,
                    fecha_fin__gt=fi,
                )
                if self.instance:
                    qs = qs.exclude(pk=self.instance.pk)
                if qs.exists():
                    c = qs.first()
                    c_ini = timezone.localtime(c.fecha_inicio).strftime('%H:%M')
                    c_fin = timezone.localtime(c.fecha_fin).strftime('%H:%M')
                    raise serializers.ValidationError(
                        f'El recurso ya tiene una reserva APROBADA para ese horario ({c_ini} - {c_fin}).'
                    )

                # Bloqueos manuales (can_bypass_antelacion mantiene bypass sobre bloqueos)
                if not can_bypass:
                    fecha = fi_local.date()
                    hi = fi_local.time()
                    hf = ff_local.time()
                    candidatos = BloqueoHorario.objects.filter(
                        recurso=recurso,
                        hora_inicio__lt=hf,
                        hora_fin__gt=hi,
                    )
                    bloqueo = next((b for b in candidatos if b.aplica_en_fecha(fecha)), None)
                    if bloqueo:
                        motivo = f' Motivo: {bloqueo.motivo}' if bloqueo.motivo else ''
                        raise serializers.ValidationError(
                            f'El recurso tiene un horario bloqueado de {bloqueo.hora_inicio.strftime("%H:%M")} a {bloqueo.hora_fin.strftime("%H:%M")}.{motivo}'
                        )

        return data


class BloqueoHorarioSerializer(serializers.ModelSerializer):
    class Meta:
        model = BloqueoHorario
        fields = [
            'id', 'recurso', 'modo', 'fecha_inicio', 'fecha_fin',
            'hora_inicio', 'hora_fin', 'motivo', 'creado_por', 'created_at',
        ]
        read_only_fields = ['creado_por', 'created_at']

    def validate(self, data):
        hi = data.get('hora_inicio', getattr(self.instance, 'hora_inicio', None))
        hf = data.get('hora_fin', getattr(self.instance, 'hora_fin', None))
        modo = data.get('modo', getattr(self.instance, 'modo', 'DIA'))
        fi = data.get('fecha_inicio', getattr(self.instance, 'fecha_inicio', None))
        ff = data.get('fecha_fin', getattr(self.instance, 'fecha_fin', None))

        if hi and hf and hf <= hi:
            raise serializers.ValidationError({'hora_fin': 'La hora de fin debe ser posterior a la de inicio.'})

        if modo == 'RANGO':
            if not ff:
                raise serializers.ValidationError({'fecha_fin': 'Para un rango de fechas debes indicar la fecha de fin.'})
            if ff < fi:
                raise serializers.ValidationError({'fecha_fin': 'La fecha de fin debe ser igual o posterior a la de inicio.'})
        elif modo == 'INDEFINIDO':
            data['fecha_fin'] = None
        elif modo == 'DIA':
            data['fecha_fin'] = None

        if fi and fi < timezone.localtime(timezone.now()).date():
            raise serializers.ValidationError({'fecha_inicio': 'No se pueden crear bloqueos para fechas pasadas.'})

        return data


class PublicSolicitudReservaSerializer(serializers.ModelSerializer):
    """Muestra solo lo mínimo para el calendario público (list y retrieve anónimo)."""

    class Meta:
        model = SolicitudReserva
        fields = ['id', 'recurso', 'titulo', 'nombre_funcionario', 'fecha_inicio', 'fecha_fin', 'estado']


class PublicManageSolicitudSerializer(serializers.ModelSerializer):
    """Serializer mínimo para public_manage VIEW (sin PII ni código secreto, RES-SEC-002)."""
    recurso_nombre = serializers.ReadOnlyField(source='recurso.nombre')

    class Meta:
        model = SolicitudReserva
        fields = [
            'id', 'recurso', 'recurso_nombre', 'titulo',
            'fecha_inicio', 'fecha_fin', 'estado', 'motivo_rechazo',
        ]


class ReservaSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReservaSetting
        fields = '__all__'
