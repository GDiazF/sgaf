from rest_framework import permissions


def user_can_manage_reservas(user) -> bool:
    """
    Criterio unificado UI/API para administrar recursos, bloqueos y settings (RES-SEC-005, RES-SEC-008).
    """
    if not user or not user.is_authenticated:
        return False
    return bool(
        user.is_superuser
        or user.is_staff
        or user.has_perm('solicitudes_reservas.can_manage_settings')
        or user.has_perm('solicitudes_reservas.add_recursoreservable')
        or user.has_perm('solicitudes_reservas.change_recursoreservable')
    )


class CanManageReservas(permissions.BasePermission):
    """Permite escritura de recursos, bloqueos y configuración a gestores autorizados."""

    def has_permission(self, request, view):
        return user_can_manage_reservas(request.user)
