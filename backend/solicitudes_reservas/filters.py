from datetime import datetime, time as dt_time
import django_filters
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from .models import SolicitudReserva


def _parse_bound(value, *, end_of_day=False):
    """
    Soporta tanto ISO datetime como fecha sola YYYY-MM-DD.
    Para lte con fecha sola incluye todo el día hasta 23:59:59.999999 en TZ local (RES-DAT-003).
    """
    if not value:
        return None
    raw = str(value).strip()
    if len(raw) == 10:
        d = parse_date(raw)
        if d:
            t = dt_time(23, 59, 59, 999999) if end_of_day else dt_time(0, 0, 0)
            return timezone.make_aware(datetime.combine(d, t), timezone.get_current_timezone())
    dt = parse_datetime(raw)
    if dt is not None:
        if timezone.is_naive(dt):
            return timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    return None


class SolicitudReservaFilter(django_filters.FilterSet):
    estado = django_filters.CharFilter(field_name='estado', lookup_expr='exact')
    recurso = django_filters.NumberFilter(field_name='recurso_id', lookup_expr='exact')
    solicitante = django_filters.NumberFilter(method='filter_solicitante')
    fecha_inicio = django_filters.CharFilter(method='filter_fecha_inicio_exact')
    fecha_inicio__gte = django_filters.CharFilter(method='filter_fecha_inicio_gte')
    fecha_inicio__lte = django_filters.CharFilter(method='filter_fecha_inicio_lte')
    fecha_fin = django_filters.CharFilter(method='filter_fecha_fin_exact')
    fecha_fin__gte = django_filters.CharFilter(method='filter_fecha_fin_gte')
    fecha_fin__lte = django_filters.CharFilter(method='filter_fecha_fin_lte')

    class Meta:
        model = SolicitudReserva
        fields = ['estado', 'recurso', 'solicitante']

    def filter_solicitante(self, queryset, name, value):
        # Evita oráculo anónimo por solicitante_id (RES-SEC-006)
        user = getattr(self.request, 'user', None)
        if not user or not user.is_authenticated:
            return queryset
        return queryset.filter(solicitante_id=value)

    def filter_fecha_inicio_exact(self, queryset, name, value):
        dt = _parse_bound(value, end_of_day=False)
        return queryset.filter(fecha_inicio=dt) if dt else queryset

    def filter_fecha_inicio_gte(self, queryset, name, value):
        dt = _parse_bound(value, end_of_day=False)
        return queryset.filter(fecha_inicio__gte=dt) if dt else queryset

    def filter_fecha_inicio_lte(self, queryset, name, value):
        dt = _parse_bound(value, end_of_day=True)
        return queryset.filter(fecha_inicio__lte=dt) if dt else queryset

    def filter_fecha_fin_exact(self, queryset, name, value):
        dt = _parse_bound(value, end_of_day=False)
        return queryset.filter(fecha_fin=dt) if dt else queryset

    def filter_fecha_fin_gte(self, queryset, name, value):
        dt = _parse_bound(value, end_of_day=False)
        return queryset.filter(fecha_fin__gte=dt) if dt else queryset

    def filter_fecha_fin_lte(self, queryset, name, value):
        dt = _parse_bound(value, end_of_day=True)
        return queryset.filter(fecha_fin__lte=dt) if dt else queryset
