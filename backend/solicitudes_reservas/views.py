import logging
from django.db import transaction
from django.db.models import ProtectedError, Q
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from core.pagination import StandardResultsSetPagination
from .emails import (
    enviar_correo_aprobacion,
    enviar_correo_nueva_solicitud,
    enviar_correo_rechazo,
)
from .filters import SolicitudReservaFilter
from .models import BloqueoHorario, RecursoReservable, ReservaSetting, SolicitudReserva
from .permissions import CanManageReservas, user_can_manage_reservas
from .serializers import (
    BloqueoHorarioSerializer,
    PublicManageSolicitudSerializer,
    PublicSolicitudReservaSerializer,
    RecursoReservableSerializer,
    ReservaSettingSerializer,
    SolicitudReservaSerializer,
)

logger = logging.getLogger(__name__)


def _default_nombre_funcionario(user) -> str:
    try:
        func = user.funcionario_profile
        if func and func.nombre_funcionario:
            return func.nombre_funcionario.strip()
    except Exception:
        pass
    full = f'{user.first_name} {user.last_name}'.strip()
    return full or user.username


class RecursoReservableViewSet(viewsets.ModelViewSet):
    queryset = RecursoReservable.objects.all()
    serializer_class = RecursoReservableSerializer
    pagination_class = None

    def get_permissions(self):
        """Lectura: cualquier usuario. Escritura: gestores autorizados (RES-SEC-008)."""
        if self.action in ('list', 'retrieve'):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated(), CanManageReservas()]

    def get_queryset(self):
        if user_can_manage_reservas(self.request.user):
            return RecursoReservable.objects.all()
        return RecursoReservable.objects.filter(activo=True)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            self.perform_destroy(instance)
        except ProtectedError:
            return Response(
                {
                    'detail': (
                        'No se puede eliminar este recurso porque tiene reservas asociadas. '
                        'Desactívalo cambiando su estado a inactivo para conservar el historial.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class SolicitudReservaViewSet(viewsets.ModelViewSet):
    queryset = SolicitudReserva.objects.all()
    serializer_class = SolicitudReservaSerializer
    pagination_class = None

    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = SolicitudReservaFilter
    search_fields = ['titulo', 'nombre_funcionario', 'descripcion', 'codigo_reserva', 'email_contacto']
    ordering_fields = ['fecha_inicio', 'fecha_fin', 'created_at', 'estado']

    def get_permissions(self):
        if self.action in ('list', 'retrieve', 'create', 'public_manage'):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated()]

    def get_throttles(self):
        if self.action == 'public_manage':
            self.throttle_scope = 'reservas_public_manage'
            return [ScopedRateThrottle()]
        if self.action == 'create' and not self.request.user.is_authenticated:
            self.throttle_scope = 'reservas_public_create'
            return [ScopedRateThrottle()]
        return super().get_throttles()

    def get_serializer_class(self):
        # Anónimo usa serializer reducido en list Y retrieve (RES-SEC-001)
        if not self.request.user.is_authenticated and self.action in ('list', 'retrieve'):
            return PublicSolicitudReservaSerializer
        return SolicitudReservaSerializer

    def filter_queryset(self, queryset):
        # Evitar oráculo anónimo por SearchFilter sobre codigo_reserva/email_contacto (RES-SEC-006)
        backends = list(self.filter_backends)
        if not self.request.user.is_authenticated:
            backends = [b for b in backends if b is not filters.SearchFilter]
        for backend in backends:
            queryset = backend().filter_queryset(self.request, queryset, self)
        return queryset

    def get_queryset(self):
        user = self.request.user
        now = timezone.now()

        # Excluir pendientes expiradas en lectura sin ejecutar DELETE en GET
        qs = (
            SolicitudReserva.objects.select_related('recurso', 'solicitante', 'aprobado_por')
            .exclude(estado='PENDIENTE', fecha_fin__lt=now)
        )

        if not user.is_authenticated:
            limit_past = now - timezone.timedelta(days=30)
            return qs.filter(fecha_inicio__gte=limit_past).order_by('-fecha_inicio')

        return qs.order_by('-fecha_inicio')

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        has_date_window = any(
            k in request.query_params
            for k in ('fecha_inicio__gte', 'fecha_inicio__lte', 'fecha_fin__gte', 'fecha_fin__lte')
        )
        wants_pagination = (
            request.query_params.get('paginated') == '1'
            or 'page' in request.query_params
            or (request.user.is_authenticated and not has_date_window)
        )
        if wants_pagination:
            paginator = StandardResultsSetPagination()
            page = paginator.paginate_queryset(queryset, request, view=self)
            if page is not None:
                serializer = self.get_serializer(page, many=True)
                return paginator.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = self.perform_create(serializer)
        # Incluir codigo_reserva una sola vez en la respuesta 201 para mostrarlo al creador (RES-UX-004)
        out_context = self.get_serializer_context()
        out_context['include_codigo_reserva'] = True
        out_serializer = SolicitudReservaSerializer(instance, context=out_context)
        headers = self.get_success_headers(out_serializer.data)
        return Response(out_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        """Crea la solicitud bajo lock por recurso, forzando PENDIENTE y nombre del perfil si corresponde."""
        user = self.request.user
        recurso = serializer.validated_data['recurso']
        fi = serializer.validated_data['fecha_inicio']
        ff = serializer.validated_data['fecha_fin']

        extra = {'estado': 'PENDIENTE'}
        if user.is_authenticated:
            extra['solicitante'] = user
            can_change_name = user.is_superuser or user.has_perm('solicitudes_reservas.can_change_reserva_name')
            if not can_change_name:
                extra['nombre_funcionario'] = _default_nombre_funcionario(user)
        else:
            extra['solicitante'] = None

        with transaction.atomic():
            RecursoReservable.objects.select_for_update().get(pk=recurso.pk)
            if SolicitudReserva.objects.filter(
                recurso=recurso,
                estado='APROBADA',
                fecha_inicio__lt=ff,
                fecha_fin__gt=fi,
            ).exists():
                raise serializers.ValidationError(
                    'El recurso ya tiene una reserva APROBADA para ese horario.'
                )
            instance = serializer.save(**extra)
            transaction.on_commit(lambda: enviar_correo_nueva_solicitud(instance))

        logger.info(
            'Reserva creada id=%s recurso=%s autenticado=%s',
            instance.id,
            instance.recurso_id,
            user.is_authenticated,
        )
        return instance

    # ─── Acción: Aprobar (con lock transaccional por recurso, RES-CON-001) ────
    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def aprobar(self, request, pk=None):
        if not (request.user.is_superuser or request.user.has_perm('solicitudes_reservas.can_approve_reserva')):
            return Response(
                {'detail': 'No tienes permiso para aprobar reservas.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        with transaction.atomic():
            solicitud = SolicitudReserva.objects.select_related('recurso', 'solicitante').filter(pk=pk).first()
            if not solicitud:
                return Response({'detail': 'Reserva no encontrada.'}, status=status.HTTP_404_NOT_FOUND)

            # Lock granular por recurso para evitar doble aprobación concurrente (RES-CON-001/002)
            RecursoReservable.objects.select_for_update().get(pk=solicitud.recurso_id)
            solicitud = (
                SolicitudReserva.objects.select_for_update(of=('self',))
                .select_related('recurso', 'solicitante')
                .get(pk=solicitud.pk)
            )

            if solicitud.estado != 'PENDIENTE':
                return Response(
                    {'detail': f'Solo se pueden aprobar reservas en estado PENDIENTE (actual: {solicitud.estado}).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if solicitud.fecha_fin < timezone.now():
                return Response(
                    {'detail': 'No se pueden aprobar reservas que ya han pasado su hora de término.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            conflicto = (
                SolicitudReserva.objects.filter(
                    recurso_id=solicitud.recurso_id,
                    estado='APROBADA',
                    fecha_inicio__lt=solicitud.fecha_fin,
                    fecha_fin__gt=solicitud.fecha_inicio,
                )
                .exclude(pk=solicitud.pk)
                .first()
            )
            if conflicto:
                c_ini = timezone.localtime(conflicto.fecha_inicio).strftime('%H:%M')
                c_fin = timezone.localtime(conflicto.fecha_fin).strftime('%H:%M')
                logger.warning(
                    'Aprobación rechazada por solape solicitud=%s conflicto=%s',
                    solicitud.id,
                    conflicto.id,
                )
                return Response(
                    {'detail': f'El recurso ya tiene una reserva APROBADA en ese horario ({c_ini} - {c_fin}).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            solicitud.estado = 'APROBADA'
            solicitud.aprobado_por = request.user
            solicitud.fecha_aprobacion = timezone.now()
            solicitud.motivo_rechazo = ''
            solicitud.save(update_fields=['estado', 'aprobado_por', 'fecha_aprobacion', 'motivo_rechazo', 'updated_at'])
            transaction.on_commit(lambda: enviar_correo_aprobacion(solicitud))

        logger.info('Reserva aprobada id=%s por user=%s', solicitud.id, request.user.pk)
        return Response(SolicitudReservaSerializer(solicitud, context={'request': request}).data)

    # ─── Acción: Rechazar ─────────────────────────────────────────────────────
    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def rechazar(self, request, pk=None):
        if not (request.user.is_superuser or request.user.has_perm('solicitudes_reservas.can_approve_reserva')):
            return Response(
                {'detail': 'No tienes permiso para rechazar reservas.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        solicitud = self.get_object()
        if solicitud.estado != 'PENDIENTE':
            return Response(
                {'detail': f'Solo se pueden rechazar reservas en estado PENDIENTE (actual: {solicitud.estado}).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if solicitud.fecha_fin < timezone.now():
            return Response(
                {'detail': 'No se pueden rechazar reservas que ya han pasado su hora de término.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        motivo = request.data.get('motivo', '').strip()
        solicitud.estado = 'RECHAZADA'
        solicitud.aprobado_por = request.user
        solicitud.fecha_aprobacion = timezone.now()
        solicitud.motivo_rechazo = motivo
        solicitud.save(update_fields=['estado', 'aprobado_por', 'fecha_aprobacion', 'motivo_rechazo', 'updated_at'])
        enviar_correo_rechazo(solicitud)
        logger.info('Reserva rechazada id=%s por user=%s', solicitud.id, request.user.pk)
        return Response(SolicitudReservaSerializer(solicitud, context={'request': request}).data)

    # ─── Acción: Finalizar (reemplaza PATCH directo de estado, RES-SEC-004) ───
    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def finalizar(self, request, pk=None):
        if not (request.user.is_superuser or request.user.has_perm('solicitudes_reservas.can_approve_reserva')):
            return Response(
                {'detail': 'No tienes permiso para finalizar reservas.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        solicitud = self.get_object()
        if solicitud.estado != 'APROBADA':
            return Response(
                {'detail': f'Solo se pueden finalizar reservas APROBADAS (actual: {solicitud.estado}).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        solicitud.estado = 'FINALIZADA'
        solicitud.save(update_fields=['estado', 'updated_at'])
        logger.info('Reserva finalizada id=%s por user=%s', solicitud.id, request.user.pk)
        return Response(SolicitudReservaSerializer(solicitud, context={'request': request}).data)

    # ─── Acción: Cancelar (conserva fila en estado CANCELADA, RES-API-008) ────
    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def cancelar(self, request, pk=None):
        solicitud = self.get_object()
        user = request.user
        if not (
            user.is_superuser
            or user.has_perm('solicitudes_reservas.delete_solicitudreserva')
            or user.has_perm('solicitudes_reservas.can_force_delete_reserva')
            or solicitud.solicitante_id == user.pk
        ):
            return Response(
                {'detail': 'No tienes permiso para cancelar esta reserva.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if solicitud.fecha_fin < timezone.now():
            return Response(
                {'detail': 'No se pueden cancelar reservas que ya han finalizado.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if solicitud.estado not in ('PENDIENTE', 'APROBADA'):
            return Response(
                {'detail': f'La reserva ya se encuentra en estado {solicitud.estado}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        solicitud.estado = 'CANCELADA'
        solicitud.save(update_fields=['estado', 'updated_at'])
        logger.info('Reserva cancelada id=%s por user=%s', solicitud.id, user.pk)
        return Response(SolicitudReservaSerializer(solicitud, context={'request': request}).data)

    # ─── Acción: Gestión Pública (solo reservas externas, RES-SEC-002/API-001) ─
    @action(detail=False, methods=['post'], permission_classes=[permissions.AllowAny])
    def public_manage(self, request):
        """Permite ver, editar o anular una reserva externa mediante su código."""
        codigo = (request.data.get('codigo_reserva') or '').strip()
        accion = (request.data.get('accion') or '').strip().upper()

        if not codigo:
            return Response({'detail': 'Código de reserva requerido.'}, status=status.HTTP_400_BAD_REQUEST)

        # Restringido a reservas externas (solicitante__isnull=True) para cerrar frontera interno/externo
        solicitud = (
            SolicitudReserva.objects.select_related('recurso')
            .filter(codigo_reserva__iexact=codigo, solicitante__isnull=True)
            .first()
        )
        if not solicitud:
            logger.warning('public_manage código inválido accion=%s', accion)
            return Response(
                {'detail': 'Código de reserva inválido o no encontrado.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if accion in ('DELETE', 'UPDATE') and solicitud.fecha_fin < timezone.now():
            return Response(
                {'detail': 'No se pueden modificar reservas que ya han finalizado.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if accion == 'VIEW':
            return Response(PublicManageSolicitudSerializer(solicitud).data)

        if accion == 'DELETE':
            if solicitud.estado == 'CANCELADA':
                return Response({'detail': 'La reserva ya fue anulada.'})
            solicitud.estado = 'CANCELADA'
            solicitud.save(update_fields=['estado', 'updated_at'])
            logger.info('Reserva externa anulada id=%s vía public_manage', solicitud.id)
            return Response({'detail': 'Reserva anulada con éxito.'})

        if accion == 'UPDATE':
            if solicitud.estado == 'CANCELADA':
                return Response(
                    {'detail': 'No se puede editar una reserva anulada.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            allowed_data = {
                k: request.data[k]
                for k in ('titulo', 'descripcion', 'fecha_inicio', 'fecha_fin')
                if k in request.data
            }
            serializer = SolicitudReservaSerializer(
                solicitud,
                data=allowed_data,
                partial=True,
                context={'request': request},
            )
            if serializer.is_valid():
                with transaction.atomic():
                    RecursoReservable.objects.select_for_update().get(pk=solicitud.recurso_id)
                    instance = serializer.save(
                        estado='PENDIENTE',
                        aprobado_por=None,
                        fecha_aprobacion=None,
                    )
                    transaction.on_commit(lambda: enviar_correo_nueva_solicitud(instance))
                logger.info('Reserva externa actualizada id=%s vía public_manage', instance.id)
                return Response(PublicManageSolicitudSerializer(instance).data)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        return Response({'detail': 'Acción no permitida.'}, status=status.HTTP_400_BAD_REQUEST)

    def perform_update(self, serializer):
        instance = self.get_object()
        user = self.request.user
        if not (
            user.is_superuser
            or user.has_perm('solicitudes_reservas.change_solicitudreserva')
            or instance.solicitante_id == user.pk
        ):
            raise serializers.ValidationError('No tienes permiso para modificar esta reserva.')
        if instance.fecha_fin < timezone.now():
            raise serializers.ValidationError('No se pueden modificar reservas que ya han finalizado.')
        extra = {}
        can_change_name = user.is_superuser or user.has_perm('solicitudes_reservas.can_change_reserva_name')
        if not can_change_name and 'nombre_funcionario' in serializer.validated_data:
            extra['nombre_funcionario'] = instance.nombre_funcionario or _default_nombre_funcionario(user)
        with transaction.atomic():
            RecursoReservable.objects.select_for_update().get(pk=instance.recurso_id)
            serializer.save(**extra)

    def perform_destroy(self, instance):
        user = self.request.user
        if not (
            user.is_superuser
            or user.has_perm('solicitudes_reservas.delete_solicitudreserva')
            or user.has_perm('solicitudes_reservas.can_force_delete_reserva')
            or instance.solicitante_id == user.pk
        ):
            raise serializers.ValidationError('No tienes permiso para eliminar esta reserva.')
        if instance.fecha_fin < timezone.now():
            raise serializers.ValidationError(
                "No se pueden eliminar reservas que ya han finalizado. Use 'Eliminar Permanentemente' si tiene el permiso."
            )
        # Mantener trazabilidad marcando CANCELADA (RES-API-008); borrado físico solo en force_delete
        instance.estado = 'CANCELADA'
        instance.save(update_fields=['estado', 'updated_at'])

    # ─── Acción: Eliminar Permanentemente (requiere permiso especial) ─────────
    @action(detail=True, methods=['delete'], permission_classes=[permissions.IsAuthenticated])
    def force_delete(self, request, pk=None):
        """Elimina físicamente cualquier reserva (requiere can_force_delete_reserva)."""
        if not (request.user.is_superuser or request.user.has_perm('solicitudes_reservas.can_force_delete_reserva')):
            return Response(
                {'detail': 'No tienes permiso para eliminar permanentemente reservas.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        solicitud = self.get_object()
        sid = solicitud.id
        solicitud.delete()
        logger.info('Reserva eliminada permanentemente id=%s por user=%s', sid, request.user.pk)
        return Response({'detail': 'Reserva eliminada permanentemente.'})


class BloqueoHorarioViewSet(viewsets.ModelViewSet):
    """CRUD para bloqueos de horario por recurso."""
    serializer_class = BloqueoHorarioSerializer
    pagination_class = None

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated(), CanManageReservas()]

    def get_queryset(self):
        qs = BloqueoHorario.objects.select_related('recurso').all()
        recurso_id = self.request.query_params.get('recurso')
        if recurso_id:
            qs = qs.filter(recurso_id=recurso_id)
        if self.request.query_params.get('vigentes') == '1':
            hoy = timezone.localtime(timezone.now()).date()
            qs = qs.filter(
                Q(modo='INDEFINIDO')
                | Q(modo='DIA', fecha_inicio__gte=hoy)
                | Q(modo='RANGO', fecha_fin__gte=hoy)
                | Q(modo='RANGO', fecha_fin__isnull=True, fecha_inicio__gte=hoy)
            )
        return qs

    def perform_create(self, serializer):
        serializer.save(creado_por=self.request.user)


class ReservaSettingViewSet(viewsets.ModelViewSet):
    """Configuración global única para el sistema de reservas."""
    queryset = ReservaSetting.objects.all()
    serializer_class = ReservaSettingSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated(), CanManageReservas()]

    def list(self, request, *args, **kwargs):
        # Solo lectura en GET: nunca inserta filas si falta el singleton (RES-API-004)
        setting = ReservaSetting.objects.filter(id=1).first() or ReservaSetting.objects.first()
        if setting is None:
            return Response({'id': 1, 'hora_inicio': '07:00:00', 'hora_fin': '18:00:00'})
        serializer = self.get_serializer(setting)
        return Response(serializer.data)
