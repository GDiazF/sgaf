from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from notificaciones.handlers import handler_reservas_pendientes
from solicitudes_reservas.models import BloqueoHorario, RecursoReservable, ReservaSetting, SolicitudReserva


def _dt_local(days_from_now: int, hour: int, minute: int = 0):
    base = timezone.localtime(timezone.now()).date() + timedelta(days=days_from_now)
    return timezone.make_aware(
        datetime.combine(base, time(hour, minute)),
        timezone.get_current_timezone(),
    )


@override_settings(
    REST_FRAMEWORK={
        'DEFAULT_AUTHENTICATION_CLASSES': ('rest_framework_simplejwt.authentication.JWTAuthentication',),
        'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated'],
        'DEFAULT_FILTER_BACKENDS': (
            'django_filters.rest_framework.DjangoFilterBackend',
            'rest_framework.filters.SearchFilter',
            'rest_framework.filters.OrderingFilter',
        ),
        'DEFAULT_PAGINATION_CLASS': 'core.pagination.StandardResultsSetPagination',
        'PAGE_SIZE': 50,
        'DEFAULT_THROTTLE_RATES': {
            'reservas_public_manage': '100/min',
            'reservas_public_create': '100/hour',
        },
    }
)
class SolicitudesReservasAuditTests(APITestCase):
    def setUp(self):
        self.setting = ReservaSetting.objects.create(id=1, hora_inicio=time(7, 0), hora_fin=time(18, 0))
        self.recurso = RecursoReservable.objects.create(
            nombre='Sala 1', tipo='SALA', capacidad=10, activo=True, dias_antelacion=0
        )
        self.recurso_ant = RecursoReservable.objects.create(
            nombre='Sala Antelacion', tipo='SALA', capacidad=6, activo=True, dias_antelacion=2
        )
        self.user_a = User.objects.create_user(username='user_a', password='pw', first_name='Ana', last_name='A')
        self.user_b = User.objects.create_user(username='user_b', password='pw', first_name='Beto', last_name='B')
        self.approver = User.objects.create_user(username='approver', password='pw', first_name='Aprob', last_name='Dor')
        perm_approve = Permission.objects.get(codename='can_approve_reserva')
        self.approver.user_permissions.add(perm_approve)

        self.manager = User.objects.create_user(username='manager', password='pw')
        perm_settings = Permission.objects.get(codename='can_manage_settings')
        self.manager.user_permissions.add(perm_settings)

    # T-API-01 / T-API-02 / RES-SEC-001
    def test_anonymous_list_and_retrieve_hide_sensitive_fields(self):
        res = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=None,
            titulo='Reunion Externa',
            nombre_funcionario='Externo',
            email_contacto='externo@slepiquique.cl',
            fecha_inicio=_dt_local(2, 10, 0),
            fecha_fin=_dt_local(2, 11, 0),
            estado='PENDIENTE',
        )
        r_list = self.client.get('/api/reservas/solicitudes/')
        self.assertEqual(r_list.status_code, 200)
        self.assertNotIn('codigo_reserva', r_list.data[0])
        self.assertNotIn('email_contacto', r_list.data[0])

        r_ret = self.client.get(f'/api/reservas/solicitudes/{res.id}/')
        self.assertEqual(r_ret.status_code, 200)
        self.assertNotIn('codigo_reserva', r_ret.data)
        self.assertNotIn('email_contacto', r_ret.data)

    # T-API-03 / RES-SEC-003
    def test_authenticated_list_hides_other_users_codes(self):
        res_b = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_b,
            titulo='Reserva B',
            nombre_funcionario='Beto B',
            email_contacto='beto@slepiquique.cl',
            fecha_inicio=_dt_local(2, 10, 0),
            fecha_fin=_dt_local(2, 11, 0),
            estado='PENDIENTE',
        )
        self.client.force_authenticate(user=self.user_a)
        resp = self.client.get('/api/reservas/solicitudes/', {
            'fecha_inicio__gte': _dt_local(1, 0, 0).strftime('%Y-%m-%d'),
            'fecha_inicio__lte': _dt_local(5, 0, 0).strftime('%Y-%m-%d'),
        })
        self.assertEqual(resp.status_code, 200)
        item = next(x for x in resp.data if x['id'] == res_b.id)
        self.assertNotIn('codigo_reserva', item)
        self.assertNotIn('email_contacto', item)

    # T-API-05 / T-API-06 / RES-SEC-004
    @patch('solicitudes_reservas.views.enviar_correo_nueva_solicitud')
    def test_estado_is_read_only_on_create_and_patch(self, _mock_mail):
        self.client.force_authenticate(user=self.user_a)
        resp = self.client.post('/api/reservas/solicitudes/', {
            'recurso': self.recurso.id,
            'titulo': 'Intento bypass',
            'nombre_funcionario': 'Otro Nombre',
            'fecha_inicio': _dt_local(2, 9, 0).isoformat(),
            'fecha_fin': _dt_local(2, 10, 0).isoformat(),
            'estado': 'APROBADA',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['estado'], 'PENDIENTE')
        # RES-SEC-009: sin permiso can_change_reserva_name se fuerza nombre del usuario
        self.assertEqual(resp.data['nombre_funcionario'], 'Ana A')

        sid = resp.data['id']
        p = self.client.patch(f'/api/reservas/solicitudes/{sid}/', {'estado': 'APROBADA'}, format='json')
        self.assertEqual(p.status_code, 200)
        self.assertEqual(SolicitudReserva.objects.get(pk=sid).estado, 'PENDIENTE')

    # T-API-07 / RES-SEC-005 / RES-SEC-008
    def test_bloqueo_write_requires_manager_permission(self):
        payload = {
            'recurso': self.recurso.id,
            'modo': 'DIA',
            'fecha_inicio': _dt_local(2, 0, 0).strftime('%Y-%m-%d'),
            'hora_inicio': '09:00:00',
            'hora_fin': '10:00:00',
        }
        self.client.force_authenticate(user=self.user_a)
        self.assertEqual(self.client.post('/api/reservas/bloqueos/', payload, format='json').status_code, 403)

        self.client.force_authenticate(user=self.manager)
        self.assertEqual(self.client.post('/api/reservas/bloqueos/', payload, format='json').status_code, 201)

    # T-API-09 / T-API-10 / RES-SEC-002 / RES-API-001
    @patch('solicitudes_reservas.views.enviar_correo_nueva_solicitud')
    def test_public_manage_view_update_delete_and_rejects_internal(self, _mock_mail):
        internal = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_a,
            titulo='Interna',
            fecha_inicio=_dt_local(2, 9, 0),
            fecha_fin=_dt_local(2, 10, 0),
        )
        # Interna no puede gestionarse por public_manage
        r_int = self.client.post('/api/reservas/solicitudes/public_manage/', {
            'codigo_reserva': internal.codigo_reserva,
            'accion': 'VIEW',
        }, format='json')
        self.assertEqual(r_int.status_code, 404)

        ext = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=None,
            titulo='Externa',
            email_contacto='ext@slepiquique.cl',
            fecha_inicio=_dt_local(2, 11, 0),
            fecha_fin=_dt_local(2, 12, 0),
        )
        self.assertEqual(len(ext.codigo_reserva), 10)

        r_view = self.client.post('/api/reservas/solicitudes/public_manage/', {
            'codigo_reserva': ext.codigo_reserva,
            'accion': 'VIEW',
        }, format='json')
        self.assertEqual(r_view.status_code, 200)
        self.assertNotIn('email_contacto', r_view.data)
        self.assertNotIn('codigo_reserva', r_view.data)

        r_upd = self.client.post('/api/reservas/solicitudes/public_manage/', {
            'codigo_reserva': ext.codigo_reserva,
            'accion': 'UPDATE',
            'titulo': 'Externa Editada',
            'fecha_inicio': _dt_local(2, 13, 0).isoformat(),
            'fecha_fin': _dt_local(2, 14, 0).isoformat(),
        }, format='json')
        self.assertEqual(r_upd.status_code, 200)
        ext.refresh_from_db()
        self.assertEqual(ext.titulo, 'Externa Editada')
        self.assertEqual(ext.estado, 'PENDIENTE')

        # DELETE público transiciona a CANCELADA (RES-API-008)
        r_del = self.client.post('/api/reservas/solicitudes/public_manage/', {
            'codigo_reserva': ext.codigo_reserva,
            'accion': 'DELETE',
        }, format='json')
        self.assertEqual(r_del.status_code, 200)
        ext.refresh_from_db()
        self.assertEqual(ext.estado, 'CANCELADA')

    # T-API-11 / RES-SEC-006
    def test_anonymous_search_cannot_oracle_codigo_reserva(self):
        ext = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=None,
            titulo='Secreto',
            email_contacto='sec@slepiquique.cl',
            fecha_inicio=_dt_local(2, 10, 0),
            fecha_fin=_dt_local(2, 11, 0),
        )
        r_all = self.client.get('/api/reservas/solicitudes/')
        r_search = self.client.get('/api/reservas/solicitudes/', {'search': 'NONEXISTENT_CODE_XYZ'})
        self.assertEqual(len(r_all.data), len(r_search.data))
        self.assertGreaterEqual(len(r_all.data), 1)
        self.assertIsNotNone(ext.codigo_reserva)

    # T-API-12 / RES-SEC-007
    def test_public_create_requires_institutional_email(self):
        resp = self.client.post('/api/reservas/solicitudes/', {
            'recurso': self.recurso.id,
            'titulo': 'Sin correo',
            'fecha_inicio': _dt_local(2, 10, 0).isoformat(),
            'fecha_fin': _dt_local(2, 11, 0).isoformat(),
        }, format='json')
        self.assertEqual(resp.status_code, 400)

        resp_bad = self.client.post('/api/reservas/solicitudes/', {
            'recurso': self.recurso.id,
            'titulo': 'Otro dominio',
            'email_contacto': 'alguien@gmail.com',
            'fecha_inicio': _dt_local(2, 10, 0).isoformat(),
            'fecha_fin': _dt_local(2, 11, 0).isoformat(),
        }, format='json')
        self.assertEqual(resp_bad.status_code, 400)

    # T-CON-01 / T-CON-03 / RES-CON-01 / RES-API-007
    @patch('solicitudes_reservas.views.enviar_correo_aprobacion')
    def test_approve_revalidates_overlap_and_state(self, _mock_mail):
        r1 = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_a,
            titulo='P1',
            fecha_inicio=_dt_local(3, 10, 0),
            fecha_fin=_dt_local(3, 11, 0),
            estado='PENDIENTE',
        )
        r2 = SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_b,
            titulo='P2',
            fecha_inicio=_dt_local(3, 10, 30),
            fecha_fin=_dt_local(3, 11, 30),
            estado='PENDIENTE',
        )
        self.client.force_authenticate(user=self.approver)
        self.assertEqual(self.client.post(f'/api/reservas/solicitudes/{r1.id}/aprobar/').status_code, 200)
        # Segunda aprobación solapada debe fallar con 400
        self.assertEqual(self.client.post(f'/api/reservas/solicitudes/{r2.id}/aprobar/').status_code, 400)
        # Re-aprobar una ya aprobada falla con 400
        self.assertEqual(self.client.post(f'/api/reservas/solicitudes/{r1.id}/aprobar/').status_code, 400)

    # T-API-16 / RES-API-003
    def test_delete_recurso_with_reservas_returns_409(self):
        SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_a,
            titulo='Activa',
            fecha_inicio=_dt_local(2, 10, 0),
            fecha_fin=_dt_local(2, 11, 0),
        )
        self.client.force_authenticate(user=self.manager)
        resp = self.client.delete(f'/api/reservas/recursos/{self.recurso.id}/')
        self.assertEqual(resp.status_code, 409)

    # T-API-20 / T-API-21 / RES-DAT-003 / RES-DAT-005
    def test_date_lte_inclusive_and_midnight_rejected(self):
        SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_a,
            titulo='Tarde',
            fecha_inicio=_dt_local(4, 15, 0),
            fecha_fin=_dt_local(4, 16, 0),
        )
        self.client.force_authenticate(user=self.user_a)
        d = _dt_local(4, 0, 0).strftime('%Y-%m-%d')
        resp = self.client.get('/api/reservas/solicitudes/', {'fecha_inicio__gte': d, 'fecha_inicio__lte': d})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), 1)

        bad = self.client.post('/api/reservas/solicitudes/', {
            'recurso': self.recurso.id,
            'titulo': 'Cruza medianoche',
            'fecha_inicio': _dt_local(4, 23, 0).isoformat(),
            'fecha_fin': _dt_local(5, 1, 0).isoformat(),
        }, format='json')
        self.assertEqual(bad.status_code, 400)

    # T-INT-03 / T-INT-05 / RES-INT-001 / RES-INT-004 / RES-DAT-002
    @patch('solicitudes_reservas.management.commands.enviar_recordatorios.enviar_correo_recordatorio', return_value=True)
    def test_campana_excludes_expired_and_recordatorio_is_idempotent(self, mock_rec):
        SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_a,
            titulo='Vencida',
            fecha_inicio=_dt_local(-2, 10, 0),
            fecha_fin=_dt_local(-2, 11, 0),
            estado='PENDIENTE',
        )
        SolicitudReserva.objects.create(
            recurso=self.recurso,
            solicitante=self.user_a,
            titulo='Manana',
            fecha_inicio=_dt_local(1, 10, 0),
            fecha_fin=_dt_local(1, 11, 0),
            estado='APROBADA',
        )
        items = handler_reservas_pendientes(self.approver)
        self.assertEqual(len(items), 0)

        call_command('enviar_recordatorios')
        call_command('enviar_recordatorios')
        self.assertEqual(mock_rec.call_count, 1)
