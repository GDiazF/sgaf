# Registro Exhaustivo de Hallazgos — Auditoría de Rendimiento y Estabilidad SGAF

Este documento detalla cada hallazgo identificado en el código fuente y configuración de `sgaf`. Cada entrada incluye sus 10 atributos obligatorios y distingue explícitamente entre hallazgos **confirmados** e **hipótesis**.

---

## Resumen Ejecutivo por Severidad

| ID | Área | Severidad | Certeza | Título resumido |
|---|---|---|---|---|
| `AUD-FE-01` | Frontend | **Crítica** | Confirmado | Bucle infinito de renders y ráfagas HTTP en `/reservas?date=...&highlight=...` |
| `AUD-BE-01` | Backend | **Crítica** | Confirmado | `SolicitudReservaViewSet` sin paginación, sin filtro por defecto y con **2N+1** |
| `AUD-BE-02` | Backend | **Crítica** | Confirmado | `DELETE` síncrono en cada `GET /api/reservas/solicitudes/` sin índice ni *fast-delete* |
| `AUD-INF-01` | Infra | **Crítica** | Confirmado | Gunicorn con 3 workers `sync`, timeout desalineado (120s vs 60s) y sin reciclaje |
| `AUD-FE-02` | Frontend | **Alta** | Confirmado | `ReservasDashboard.jsx` solicita `solicitudes/` sin filtro de fecha y refetchea en cada interacción |
| `AUD-FE-03` | Frontend | **Alta** | Confirmado | Polling cada 30s (7 req/pestaña) sin `visibilityState`, sin in-flight guard ni `AbortController` |
| `AUD-BE-03` | Backend | **Alta** | Confirmado | `/api/establecimientos/?limit=1` ignora `limit=1` (`page_size=1000`) y sufre **2N+1** |
| `AUD-BE-04` | Backend | **Alta** | Confirmado | `AuditRequestMiddleware` duplica decodificación JWT y query `auth_user` en cada request |
| `AUD-DB-01` | BD | **Alta** | Confirmado | Ausencia de índices críticos en `SolicitudReserva`, `Notificacion` y `AuditLog` |
| `AUD-DB-02` | BD | **Alta** | Confirmado | `DATABASES` sin `CONN_MAX_AGE` ni `statement_timeout`; `SESSION_SAVE_EVERY_REQUEST=True` |
| `AUD-INF-02` | Infra | **Alta** | Confirmado | Nginx sin `proxy_buffers` (temp file en disco), sin `gzip`, `Connection: upgrade` y sin timeouts |
| `AUD-INF-03` | Infra | **Alta** | Confirmado* | Disco al 86 % (sin rotación de logs/backups/imágenes) y contenedores sin `mem_limit`/`cpus` |
| `AUD-BE-05` | Backend | **Media-Alta** | Confirmado | `/api/notificaciones/fuentes-vivas/` desperdicia `prefetch_related` y carga usuarios en memoria |
| `AUD-BE-06` | Backend | **Media-Alta** | Confirmado | Playwright mantiene `_pw_runtime` (Node.js) vivo por horas y bloquea workers sync hasta 90s |
| `AUD-FE-04` | Frontend | **Media** | Confirmado | `api.js` sin `timeout` global y sin lock en refresh JWT ante `401` concurrentes |
| `AUD-BE-07` | Backend | **Media** | Confirmado | `UnboundLocalError: found` en `pdf_utils.py:49` ejecutado síncronamente en `post_save` |
| `AUD-BE-08` | Backend | **Media** | Confirmado | Tareas pesadas síncronas (Firma/MP/PDF/Excel), `FILE_UPLOAD_MAX_MEMORY_SIZE=200MB` e hilos sin `close_old_connections` |
| `AUD-DB-03` | BD | **Media** | Confirmado | `select_for_update()` retenido durante SMTP síncrono y `audit_pre_save` global |
| `AUD-DB-04` | BD | **Media** | Confirmado | PostgreSQL 16 con defaults sin tuning ni slow query logging |
| `AUD-INF-04` | Infra | **Media** | Confirmado | Ausencia de `healthcheck` en `backend` y `frontend` y `depends_on` sin `service_healthy` |
| `AUD-INF-05` | Infra | **Media** | Confirmado | Falta de observabilidad (`LOGGING` Django, tiempos en Nginx/Gunicorn, métricas) |
| `AUD-FE-05` | Frontend | **Baja** | Confirmado | Falta de caché de catálogos (`recursos/`, `settings/`) y `setTimeout` sin cleanup |

---

## 1. Hallazgos de Frontend

### `AUD-FE-01` — Bucle infinito de renders y ráfagas HTTP en `/reservas?date=...&highlight=...`
- **Identificador:** `AUD-FE-01`
- **Severidad:** Crítica
- **Archivo y líneas de código:** `frontend/src/pages/reservas/ReservasDashboard.jsx` (líneas 242–246 y 277–336)
- **Evidencia:**
  ```jsx
  // Líneas 242-246
  useEffect(() => {
    fetchData()
    const interval = setInterval(() => fetchData({ silent: true }), 30000)
    return () => clearInterval(interval)
  }, [currentDate, viewMode, filtroRecurso])

  // Líneas 286-291 y 300-336
  if (dateParam) {
    const newDate = new Date(`${dateParam}T12:00:00`)
    if (!isNaN(newDate.getTime())) {
      setCurrentDate(newDate) // nueva referencia Date en cada ejecución
    }
    ...
  }
  if (highlightParam && !loading && reservas.length > 0) {
    ...
    } else if (!loading) { // inalcanzable si reservas.length === 0
      processedSearch.current = location.search
      clearDeepLinkParams()
    }
    return
  }
  ...
  }, [location.search, loading, reservas, currentDate, clearDeepLinkParams])
  ```
- **Descripción técnica:** Al ingresar con `?date=...&highlight=...` (ruta generada al hacer clic en notificaciones), `loading` comienza en `true` y `reservas` en `[]`. El efecto `L277` llama a `setCurrentDate(new Date(...))` sin marcar `processedSearch.current`. Como `currentDate` está incluido erróneamente en las dependencias del propio efecto (`L336`) sin leerse, cada nueva instancia `Date` (`Object.is` falso) vuelve a disparar ambos efectos en cascada: `L242` lanza otros 4 requests HTTP + `setLoading(true)` (con 750 ms de espera artificial en `L224-227`) y `L277` vuelve a crear otro `new Date(...)`. Además, si la API devuelve `[]` o falla con 504, el `else if (!loading)` de `L325` nunca se alcanza porque está anidado dentro de `reservas.length > 0`.
- **Impacto potencial:** Genera tormentas continuas de peticiones hacia los 4 endpoints de reservas desde un único navegador, saturando en segundos los 3 workers síncronos de Gunicorn y provocando caídas globales (HTTP 504/499).
- **Nivel de certeza:** Confirmado en código (causa directa de las ráfagas observadas en `/reservas?date=2026-12-28&highlight=1526`).
- **Propuesta de corrección:**
  1. Eliminar `currentDate` de las dependencias del efecto deep-link (`L336`).
  2. Separar la aplicación de `dateParam` (ejecutar una sola vez por `location.search` usando un ref dedicado, y solo llamar `setCurrentDate` si `toDateStr(prev) !== dateParam`) de la resolución de `highlightParam`.
  3. Sacar el `else if (!loading)` fuera de la guarda `reservas.length > 0` para que, si la carga termina sin encontrar el ID (o vacía), se limpie el deep-link y no se reintente indefinidamente.
- **Riesgos asociados:** Bajo. Debe verificarse que al hacer clic en una notificación el calendario siga posicionándose en la fecha correcta y resaltando la tarjeta `reserva-${id}`.
- **Pruebas necesarias para validar la corrección:**
  - Abrir `/reservas?date=2026-12-28&highlight=1526` en DevTools (Network) y verificar que se realiza exactamente 1 carga inicial (no bucle), se limpia la URL y se resalta la reserva.
  - Probar con un `highlight` inexistente y con error HTTP 500/504 simulado: confirmar que no se generan reintentos en bucle.

---

### `AUD-FE-02` — `ReservasDashboard.jsx` solicita `/api/reservas/solicitudes/` sin filtro de fecha y refetchea en cada interacción
- **Identificador:** `AUD-FE-02`
- **Severidad:** Alta
- **Archivo y líneas de código:** `frontend/src/pages/reservas/ReservasDashboard.jsx` (líneas 208–216, 242–246, 182–197, 1115); contraste en `frontend/src/pages/reservas/PublicReservas.jsx` (líneas 118–125).
- **Evidencia:**
  ```jsx
  // ReservasDashboard.jsx:208-214
  const [rRes, sRes, tRes] = await Promise.all([
    api.get('reservas/recursos/'),
    api.get('reservas/solicitudes/'), // SIN filtro de fecha
    api.get('reservas/settings/').catch(...),
  ])
  // ReservasDashboard.jsx:242-246
  useEffect(() => {
    fetchData()
    const interval = setInterval(() => fetchData({ silent: true }), 30000)
    return () => clearInterval(interval)
  }, [currentDate, viewMode, filtroRecurso])
  ```
- **Descripción técnica:** A diferencia de `PublicReservas.jsx:122-124` (que envía `fecha_inicio__gte` y `fecha_inicio__lte` recibiendo ~24 KB), `ReservasDashboard.jsx` descarga el historial completo (~767 KB) en cada carga. Peor aún, `useEffect` (`L246`) depende de `[currentDate, viewMode, filtroRecurso]` aunque `fetchData()` no usa ninguno de esos valores, por lo que cada cambio de semana, vista o chip de filtro vuelve a descargar los 767 KB + 3 endpoints más. En pantallas ≤1023 px, `L182-197` cambia `viewMode` al montar y provoca una doble carga inicial.
- **Impacto potencial:** Multiplica el tráfico pesado (767 KB / ~2,3 s de CPU en backend) por cada interacción del usuario y cada tick de 30 s.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:**
  1. Enviar rango de fechas (`fecha_inicio__gte` y `fecha_inicio__lte`) en `ReservasDashboard.jsx` acorde a la ventana visible (con margen razonable, p. ej. mes actual ±1 semana o ventana semanal/mensual).
  2. Cargar el historial completo de `HistorialDrawer` (`L1115`) bajo demanda (al abrir el drawer) con paginación del servidor, en lugar de mantener toda la historia en el estado del calendario.
  3. Quitar `filtroRecurso` (filtrado local) y `viewMode` de las dependencias de `fetchData` si el rango ya cubre la vista; cargar `recursos/` y `settings/` una sola vez al montar (y al editar recursos/configuración).
- **Riesgos asociados:** Medio — debe revisarse que `HistorialDrawer` y el conteo de pendientes no dependan de tener todo el histórico cargado en memoria desde el inicio.
- **Pruebas necesarias para validar la corrección:**
  - Verificar en Network que `GET /api/reservas/solicitudes/` incluye `fecha_inicio__gte` y `fecha_inicio__lte` y pesa ~20–30 KB.
  - Verificar que cambiar el filtro de recurso no dispara nuevas peticiones HTTP.
  - Verificar que `HistorialDrawer` muestra resultados paginados correctamente al abrirse.

---

### `AUD-FE-03` — Polling cada 30 s (y 5 s en tickets) sin `visibilityState`, sin in-flight guard ni `AbortController`
- **Identificador:** `AUD-FE-03`
- **Severidad:** Alta
- **Archivo y líneas de código:**
  - `frontend/src/components/Layout.jsx` (líneas 95–115, 117–151, 153–166)
  - `frontend/src/pages/reservas/ReservasDashboard.jsx` (línea 244)
  - `frontend/src/pages/reservas/PublicReservas.jsx` (línea 150)
  - `frontend/src/pages/tickets/TicketDetail.jsx` (línea 66 — cada **5 s**)
- **Evidencia:**
  ```jsx
  // Layout.jsx:108, 144, 163
  const interval = setInterval(fetchLive, 30000)       // notificaciones/fuentes-vivas/
  const interval = setInterval(fetchNotifs, 30000)     // notificaciones/?page_size=20&ordering=-fecha_creacion
  const interval = setInterval(checkHealth, 30000)     // establecimientos/?limit=1 (timeout: 5000)
  ```
- **Descripción técnica:** No existe ningún uso de `document.visibilityState` / `visibilitychange`, `AbortController` ni bandera de solicitud en vuelo (*in-flight guard*) en todo `frontend/src/`. Cada pestaña abierta en `/reservas` dispara **7 requests cada 30 s** incluso si está en segundo plano o minimizada. Si el backend tarda >30 s durante una degradación, las rondas de `setInterval` se superponen acumulando peticiones concurrentes que alimentan el colapso y generan errores HTTP 499 al cambiar de vista.
- **Impacto potencial:** Genera una carga basal proporcional a `N_usuarios × M_pestañas_abiertas` y amplifica exponencialmente cualquier lentitud del backend por superposición de solicitudes.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:**
  1. Crear un hook reutilizable `useSafePolling(fn, intervalMs, options)` que: pause cuando `document.hidden === true`, reanude al volver visible, impida solapamiento (espere a que termine la ejecución anterior antes de programar la siguiente con `setTimeout` recursivo o flag `inFlightRef`), y cancele requests pendientes con `AbortController` al desmontar.
  2. Reemplazar el heartbeat `GET establecimientos/?limit=1` de `Layout.jsx:156` por un endpoint dedicado liviano `/api/health/` (sin DB ni ORM) o reutilizar el estado de red de los polls existentes.
  3. Evaluar espaciar el polling de `TicketDetail.jsx` (de 5 s a 10–15 s con pausa en pestaña oculta).
- **Riesgos asociados:** Bajo — los usuarios con pestaña oculta verán la actualización inmediatamente al volver a la pestaña (evento `visibilitychange`).
- **Pruebas necesarias para validar la corrección:**
  - Dejar la pestaña en segundo plano durante 2 minutos y verificar 0 peticiones en Network; al regresar, confirmar 1 actualización limpia.
  - Simular respuesta lenta (>30 s) con throttling en DevTools y verificar que no se lanzan peticiones solapadas.

---

### `AUD-FE-04` — Cliente HTTP `api.js` sin `timeout` global y sin deduplicación en refresh JWT (`401`)
- **Identificador:** `AUD-FE-04`
- **Severidad:** Media
- **Archivo y líneas de código:** `frontend/src/api.js` (líneas 6–9, 46–77); `frontend/src/pages/reservas/public/publicApi.js` (líneas 1–6).
- **Evidencia:**
  ```js
  // api.js:6-9 y 52-60
  const api = axios.create({ baseURL: BASE_URL, withCredentials: true }) // sin timeout
  ...
  if (error.response?.status === 401 && !originalRequest._retry && ...) {
    originalRequest._retry = true
    const response = await axios.post(`${BASE_URL}token/refresh/`, { refresh: refreshToken })
  ```
- **Descripción técnica:** `api` y `publicApi` no configuran `timeout` por defecto. Además, el interceptor de `401` no serializa ni comparte la promesa de refresh: cuando el `access_token` expira durante una ráfaga de 7 polls simultáneos, los 7 requests disparan 7 llamadas concurrentes a `POST /api/token/refresh/` y 7 reintentos.
- **Impacto potencial:** Peticiones colgadas indefinidamente en el navegador y ráfagas innecesarias de `token/refresh/` al expirar sesiones.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:** Configurar un `timeout` razonable por defecto (p. ej. 20.000–30.000 ms, manteniendo overrides mayores en exportaciones/Mercado Público/Firma) e implementar un patrón *single-flight* (`refreshPromise` compartida) en el interceptor `401`.
- **Riesgos asociados:** Bajo — verificar que endpoints legítimamente lentos (PDF/Firma/Mercado Público) mantengan su timeout explícito por llamada.
- **Pruebas necesarias para validar la corrección:** Expirar manualmente el `access_token` y disparar 5 requests simultáneos; verificar en Network una sola llamada a `POST /api/token/refresh/` y resolución correcta de los 5 requests.

---

### `AUD-FE-05` — Ausencia de caché de catálogos casi estáticos y `setTimeout` sin cleanup
- **Identificador:** `AUD-FE-05`
- **Severidad:** Baja
- **Archivo y líneas de código:** `frontend/src/pages/reservas/ReservasDashboard.jsx` (líneas 209, 211, 320–326, 496); `frontend/src/pages/reservas/PublicReservas.jsx` (líneas 121, 126, 328).
- **Evidencia:** `reservas/recursos/` y `reservas/settings/` se piden cada 30 s junto a `solicitudes/`. `setTimeout` en `L320-326` y `L496` no guardan ID para `clearTimeout` al desmontar.
- **Descripción técnica:** Catálogos que cambian raramente se reconsultan en cada ciclo de polling. Los `setTimeout` de UI sin limpieza pueden ejecutar `setState` tras desmontar el componente.
- **Impacto potencial:** Tráfico redundante evitable (~28 % de las peticiones de polling de reservas) y posibles advertencias/efectos residuales de UI.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:** Separar la carga de catálogos (`recursos/`, `settings/`) del ciclo de polling de 30 s (cargar al montar y tras guardar cambios en `AdminRecursosModal`), y limpiar los `setTimeout` con refs en `useEffect` cleanup.
- **Riesgos asociados:** Mínimo — si un administrador modifica un recurso o horario mientras otro usuario tiene la pestaña abierta, lo verá al recargar o tras un TTL mayor (ej. 5–10 min).
- **Pruebas necesarias para validar la corrección:** Confirmar en Network que el polling de 30 s solo consulta `solicitudes/` (con filtro de fecha) y `bloqueos/`.

---

## 2. Hallazgos de Backend

### `AUD-BE-01` — `SolicitudReservaViewSet` sin paginación, sin filtro de fecha por defecto y con problema **2N+1**
- **Identificador:** `AUD-BE-01`
- **Severidad:** Crítica
- **Archivo y líneas de código:**
  - `backend/solicitudes_reservas/views.py` (líneas 37–40, 62–80)
  - `backend/solicitudes_reservas/serializers.py` (líneas 11–30)
- **Evidencia:**
  ```python
  # views.py:37-40, 62-80
  class SolicitudReservaViewSet(viewsets.ModelViewSet):
      queryset = SolicitudReserva.objects.all()
      serializer_class = SolicitudReservaSerializer
      pagination_class = None
      ...
      def get_queryset(self):
          ...
          if user.is_staff:
              return SolicitudReserva.objects.all().order_by('-fecha_inicio')
          return SolicitudReserva.objects.all().order_by('-fecha_inicio')

  # serializers.py:11-30
  class SolicitudReservaSerializer(serializers.ModelSerializer):
      recurso_nombre = serializers.ReadOnlyField(source='recurso.nombre')
      solicitante_email = serializers.SerializerMethodField()
      ...
      def get_solicitante_email(self, obj):
          if obj.solicitante:
              nombre = f"{obj.solicitante.first_name} {obj.solicitante.last_name}".strip()
              return nombre or obj.solicitante.username
  ```
- **Descripción técnica:** Para usuarios autenticados, `GET /api/reservas/solicitudes/` sin parámetros de fecha devuelve toda la tabla histórica sin paginar (~767 KB). Al no usar `select_related('recurso', 'solicitante')`, el serializer dispara **2 queries SQL adicionales por cada fila** (una a `recurso` y otra a `auth_user`). Para ~1.500–1.900 filas, un único GET ejecuta ~3.000–3.800 consultas SQL e instancia miles de objetos ORM en Python.
- **Impacto potencial:** Explica directamente el tiempo de respuesta de 2,2–2,36 s en operación normal y la saturación al 160,93 % de CPU en estado `Rl` de los 3 workers de Gunicorn cuando llegan ráfagas concurrentes.
- **Nivel de certeza:** Confirmado en código (número exacto de filas en producción estimado por tamaño del JSON).
- **Propuesta de corrección:**
  1. Agregar `.select_related('recurso', 'solicitante', 'aprobado_por')` en `get_queryset()`.
  2. Mantener soporte a filtros de fecha (`fecha_inicio__gte`, `fecha_inicio__lte`) y definir una ventana temporal por defecto segura o paginación opcional cuando no se envían filtros (coordinado con `AUD-FE-02` para no romper el contrato con el frontend).
  3. Evaluar un serializer liviano para vista calendario si existen campos extensos no usados en las tarjetas.
- **Riesgos asociados:** Medio si se activa paginación sin coordinar con el frontend (que espera array o `results`); bajo si se agrega `select_related` primero (100 % retrocompatible).
- **Pruebas necesarias para validar la corrección:**
  - Test Django con `assertNumQueries(<=3)` sobre `GET /api/reservas/solicitudes/` con 100+ registros.
  - Benchmark local comparando tiempo de respuesta y número de queries antes vs. después.

---

### `AUD-BE-02` — Operación `DELETE` síncrona en `get_queryset()` en cada `GET /api/reservas/solicitudes/` sin índice ni *fast-delete*
- **Identificador:** `AUD-BE-02`
- **Severidad:** Crítica
- **Archivo y líneas de código:**
  - `backend/solicitudes_reservas/views.py` (línea 66)
  - `backend/core/audit_signals.py` (líneas 245–263)
  - `backend/solicitudes_reservas/management/commands/cleanup_reservas.py`
- **Evidencia:**
  ```python
  # views.py:62-66
  def get_queryset(self):
      user = self.request.user
      # ─ LIMPIEZA: Eliminar físicamente las reservas PENDIENTES expiradas ─
      SolicitudReserva.objects.filter(estado='PENDIENTE', fecha_fin__lt=timezone.now()).delete()
  ```
- **Descripción técnica:** Cada solicitud `GET` (incluyendo cada tick de polling de 30 s y cada iteración de una ráfaga) ejecuta un `.delete()` sobre `estado='PENDIENTE'` y `fecha_fin < now()`, columnas sin índice. Además, `core/audit_signals.py:245` registra `@receiver(post_delete)` global sin `sender`, lo que impide a Django usar *fast-delete*: Django ejecuta primero un `SELECT` para recolectar instancias en Python y, si hay expiradas, dispara `post_delete` → `AuditLog.objects.create(...)` (más `str(instance)` que consulta `self.recurso` por cada fila). Ya existe el management command `cleanup_reservas.py` para esta tarea.
- **Impacto potencial:** Rompe la idempotencia de `GET`, ejecuta full scans repetitivos en cada lectura, genera contención de escritura si varias peticiones intentan borrar las mismas filas simultáneamente y añade overhead de auditoría.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:**
  1. Eliminar la línea `SolicitudReserva.objects.filter(...).delete()` de `get_queryset()`.
  2. Si se requiere ocultar pendientes expiradas en tiempo real antes de que corra el cron `cleanup_reservas`, excluirlas en lectura con `.exclude(estado='PENDIENTE', fecha_fin__lt=timezone.now())` y ejecutar `cleanup_reservas` periódicamente vía cron/scheduler.
- **Riesgos asociados:** Bajo — validar que el cron de `scripts/cleanup_expired_data.sh` (o equivalente) esté activo en producción para la purga física periódica.
- **Pruebas necesarias para validar la corrección:** Test unitario confirmando que `GET /api/reservas/solicitudes/` no ejecuta sentencias `DELETE` ni `INSERT` en `core_auditlog`, y que excluye reservas pendientes expiradas.

---

### `AUD-BE-03` — `/api/establecimientos/?limit=1` ignora `limit=1` y ejecuta **2N+1** cada 30 s
- **Identificador:** `AUD-BE-03`
- **Severidad:** Alta
- **Archivo y líneas de código:**
  - `backend/establecimientos/views.py` (líneas 15–22)
  - `backend/establecimientos/pagination.py` (líneas 1–6)
  - `backend/establecimientos/serializers.py` (líneas 14–27)
  - `frontend/src/components/Layout.jsx` (línea 156)
- **Evidencia:**
  ```python
  # establecimientos/pagination.py:3-6
  class LargeResultsSetPagination(PageNumberPagination):
      page_size = 1000
      page_size_query_param = 'page_size'
      max_page_size = 1000

  # establecimientos/views.py:15-18
  class EstablecimientoViewSet(viewsets.ModelViewSet):
      queryset = Establecimiento.objects.all() # sin select_related/prefetch_related
      serializer_class = EstablecimientoSerializer
      pagination_class = LargeResultsSetPagination
  ```
- **Descripción técnica:** `Layout.jsx:156` llama a `GET establecimientos/?limit=1` cada 30 s por pestaña como chequeo de conectividad. Sin embargo, `LargeResultsSetPagination` es `PageNumberPagination` (espera `page_size`, no `limit`) y tiene `page_size = 1000`. En consecuencia, **devuelve todos los establecimientos** (hasta 1.000) y, al carecer de `select_related('tipo')` y `prefetch_related('telefonos')`, ejecuta **$2N + 2$ queries SQL** en cada ping.
- **Impacto potencial:** Convierte un supuesto healthcheck liviano en un endpoint costoso en CPU/DB ejecutado cada 30 s desde todas las pestañas autenticadas del sistema.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:**
  1. Agregar `.select_related('tipo').prefetch_related('telefonos')` en `EstablecimientoViewSet.queryset`.
  2. Exponer un endpoint `/api/health/` liviano (sin DB o con `SELECT 1` opcional para healthcheck Docker) y apuntar el check de `Layout.jsx` a ese endpoint (o a `page_size=1` como transición si se requiere compatibilidad inmediata).
- **Riesgos asociados:** Mínimo — 100 % retrocompatible en `EstablecimientoViewSet`.
- **Pruebas necesarias para validar la corrección:** Test con `assertNumQueries(<=4)` en `GET /api/establecimientos/` con múltiples establecimientos y teléfonos; verificar que `Layout.jsx` deje de llamar a `establecimientos/?limit=1`.

---

### `AUD-BE-04` — Doble decodificación JWT y doble query a `auth_user` en cada request API
- **Identificador:** `AUD-BE-04`
- **Severidad:** Alta
- **Archivo y líneas de código:** `backend/core/audit_middleware.py` (líneas 14–33) y `backend/core/utils/thread_local.py` (líneas 24–34).
- **Evidencia:**
  ```python
  # core/audit_middleware.py:18-27
  if not user or isinstance(user, AnonymousUser):
      try:
          auth = JWTAuthentication().authenticate(request)
          if auth:
              user, token = auth
              request.user = user
      except Exception:
          pass
  ```
- **Descripción técnica:** `AuditRequestMiddleware.process_request()` autentica el JWT y consulta `auth_user` en cada request API. Acto seguido, al entrar a cualquier `APIView`/`ViewSet`, DRF ejecuta nuevamente `JWTAuthentication().authenticate(request)` (no reutiliza `request.user` de Django), duplicando la verificación criptográfica y la consulta a `auth_user` en el 100 % del tráfico API (incluyendo todos los `GET` de solo lectura que no generan registros de auditoría). `thread_local.get_current_user()` ya lee `request.user` de forma diferida.
- **Impacto potencial:** Duplica el costo de autenticación y añade 1 query innecesaria a PostgreSQL en cada petición del sistema.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:** Evitar ejecutar `JWTAuthentication().authenticate(request)` en `process_request()` para métodos seguros (`GET`, `HEAD`, `OPTIONS`) o delegar la resolución del usuario a `get_current_user()` (que ya se invoca únicamente cuando un signal de escritura/borrado registra un `AuditLog`, momento en que DRF ya autenticó `request.user`).
- **Riesgos asociados:** Bajo — verificar que en señales `post_save`/`post_delete` disparadas desde DRF, `get_current_user()` obtenga correctamente el usuario autenticado (DRF envuelve `request` en su propio `Request`, por lo que puede sincronizarse `request._request.user = request.user` en una subclase de `JWTAuthentication` o resolver perezosamente solo en escrituras).
- **Pruebas necesarias para validar la corrección:**
  - Test comprobando que un `GET` autenticado con JWT consulta `auth_user` exactamente 1 vez.
  - Test comprobando que un `POST`/`PUT`/`DELETE` autenticado sigue registrando `AuditLog.user` correctamente.

---

### `AUD-BE-05` — `/api/notificaciones/fuentes-vivas/` desperdicia `prefetch_related` y materializa usuarios en memoria
- **Identificador:** `AUD-BE-05`
- **Severidad:** Media-Alta
- **Archivo y líneas de código:** `backend/notificaciones/services.py` (líneas 56–108, 456–532); `backend/notificaciones/handlers.py` (líneas 13–48).
- **Evidencia:**
  ```python
  # notificaciones/services.py:488-491 y 512-514
  fuentes = FuenteViva.objects.filter(activo=True).prefetch_related('usuarios', 'grupos', 'roles')
  ...
  tiene_m2m = (
      fuente.usuarios.exists() or fuente.grupos.exists() or fuente.roles.exists()
  )
  ```
- **Descripción técnica:** Aunque `construir_fuentes_vivas_para()` hace `prefetch_related('usuarios', 'grupos', 'roles')`, `usuario_puede_ver_fuente_viva()` llama `.exists()` y `.filter(...)`, lo cual **bypassea la caché de prefetch** y dispara múltiples queries SQL por cada `FuenteViva` activa. Además, si una fuente no tiene M2M asignados, el fallback llama a `resolver_destinatarios_tipo()`, que carga en memoria a **todos los usuarios** de todos los grupos/roles para comprobar si `user.pk` está en la lista.
- **Impacto potencial:** ~8–15+ queries redundantes por cada poll de 30 s en todas las pestañas activas.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:**
  1. Usar los conjuntos ya prefetcheados en Python (`len(fuente.usuarios.all())`, `any(u.pk == user.pk for u in fuente.usuarios.all())`) o consultas `Exists()`/IDs acotadas al `user.pk` actual en lugar de materializar todos los usuarios del sistema.
  2. Cachear el resultado por usuario (o el listado de reservas pendientes por 10–15 s) cuando se habilite caché compartida.
- **Riesgos asociados:** Bajo — asegurar que la lógica de permisos de visibilidad de campana se mantenga idéntica para superusuarios, staff y funcionarios en grupos.
- **Pruebas necesarias para validar la corrección:** Test con `assertNumQueries` comparando superusuario, usuario con permiso y usuario sin permiso en `GET /api/notificaciones/fuentes-vivas/`.

---

### `AUD-BE-06` — Ciclo de vida de Playwright mantiene proceso hijo Node.js vivo por horas y bloquea workers sync hasta 90 s
- **Identificador:** `AUD-BE-06`
- **Severidad:** Media-Alta
- **Archivo y líneas de código:** `backend/documentos/renderer.py` (líneas 1472–1579, 1598, 1716–1729).
- **Evidencia:**
  ```python
  # documentos/renderer.py:1502-1509, 1552, 1716
  def _close_browser_only():
      global _pw_browser
      if _pw_browser is not None:
          try:
              _pw_browser.close()
          except Exception:
              pass
          _pw_browser = None
  # _pw_runtime.stop() NUNCA se llama en idle, solo en atexit (hilo principal)
  ...
  return future.result(timeout=90) # bloquea worker sync de Gunicorn
  ```
- **Descripción técnica:** Tras 300 s de inactividad, `_idle_close_browser()` cierra Chromium (`_pw_browser`), pero **nunca llama a `_pw_runtime.stop()`**. Sin `--max-requests` en Gunicorn, el proceso hijo Node.js del driver de Playwright y el hilo `sgaf-playwright-pdf_0` permanecen vivos por horas en cada worker. Adicionalmente, `atexit` intenta detener `_pw_runtime` desde el hilo principal (hilo distinto al `_pdf_executor`), pudiendo fallar silenciosamente. Durante la generación de PDF, `future.result(timeout=90)` y `wait_until='networkidle'` bloquean el worker síncrono de Gunicorn.
- **Impacto potencial:** Contribuye al consumo sostenido de memoria (~862 MiB en el contenedor backend sobre 3,7 GiB RAM) y representa un riesgo alto de agotamiento de los 3 workers sync si 3 usuarios generan/previsualizan PDFs al mismo tiempo. No hay evidencia de que sea la causa primaria de los incidentes actuales de CPU 160 %, pero sí un riesgo latente grave de estabilidad y RAM.
- **Nivel de certeza:** Confirmado en código (causa del proceso hijo persistente) / Hipótesis (proporción exacta de los 862 MiB atribuible al driver vs. Python/Chromium).
- **Propuesta de corrección:**
  1. En `_idle_close_browser()`, ejecutar el cierre completo (`_pw_browser.close()` **y** `_pw_runtime.stop()`) **dentro del mismo hilo `_pdf_executor`** y reducir `_PDF_BROWSER_IDLE_SECONDS` (p. ej. 60–120 s).
  2. Cambiar `wait_until='networkidle'` a `wait_until='load'` (o `domcontentloaded` + espera explícita de `document.fonts.ready`) y reducir el timeout para evitar bloqueos prolongados si un recurso externo no responde.
  3. A mediano plazo, aislar la generación de PDFs a un servicio/worker dedicado o limitar concurrencia global.
- **Riesgos asociados:** Medio — reducir el idle timer aumenta ligeramente la latencia del primer PDF tras inactividad (~0,5–1 s de arranque de Chromium), pero libera memoria y procesos hijos. Verificar que los PDFs sigan renderizando imágenes y fuentes correctamente con `wait_until='load'`.
- **Pruebas necesarias para validar la corrección:** Generar un PDF, esperar el intervalo de idle y comprobar con `ps` dentro del contenedor de pruebas que desaparecen tanto Chromium como el proceso hijo `node .../playwright/driver`.

---

### `AUD-BE-07` — `UnboundLocalError: found` en compresión automática de PDFs dentro de `post_save`
- **Identificador:** `AUD-BE-07`
- **Severidad:** Media
- **Archivo y líneas de código:**
  - `backend/core/utils/pdf_utils.py` (líneas 28–51, 73)
  - `backend/core/signals.py` (líneas 15–64)
  - `docker/backend.Dockerfile` (líneas 10–14)
- **Evidencia:**
  ```python
  # core/utils/pdf_utils.py:41-51
  gs_bin_paths = glob.glob(r"C:\Program Files\gs\gs*\bin\gswin64c.exe")
  if gs_bin_paths:
      gs_bin_paths.sort(reverse=True)
      gs_cmd = gs_bin_paths[0]
      found = True
  if not found: # <-- UnboundLocalError cuando gs_bin_paths está vacío
      logger.error("Ghostscript not found. Please add it to PATH.")
      return False
  ```
- **Descripción técnica:** `ghostscript` no está instalado en `backend.Dockerfile`. Al guardar cualquier `RegistroPago` (o los otros 4 modelos en `core/signals.py`), `compress_pdf()` ejecuta 2 `subprocess.run` fallidos (`gs`, `gswin64c`), busca en `C:\Program Files\gs\...` sin resultados y falla en línea 49 porque `found` nunca fue inicializada en `False`. Además, `compress_pago_comprobante` (`signals.py:17`) y `compress_rc_document` (`signals.py:28`) no validan `if created:`, ejecutándose en cada `.save()`.
- **Impacto potencial:** Ruido constante de errores en producción y overhead innecesario de 2 `fork/exec` por cada `save()`. **Riesgo latente alto:** si se instalara Ghostscript sin mover esto fuera del request HTTP, `subprocess.run(gs_command)` (sin `timeout`) bloquearía workers sync de Gunicorn con alta CPU en cada subida/guardado.
- **Nivel de certeza:** Confirmado en código (causa exacta del error `Pago Comprobante 4687`).
- **Propuesta de corrección:**
  1. Inicializar `found = False` (o reemplazar la detección por `shutil.which('gs')` cacheado a nivel de módulo para evitar `fork/exec` repetidos).
  2. Agregar timeout explícito si se mantiene `compress_pdf`, y deshabilitar o ejecutar solo bajo condición explícita (`if created:` o archivo realmente modificado) y preferiblemente fuera del request síncrono.
- **Riesgos asociados:** Mínimo — hoy en producción la compresión nunca se ejecutaba por falta de `gs`.
- **Pruebas necesarias para validar la corrección:** Test unitario llamando a `compress_pdf()` sin `gs` instalado verificando retorno `False` sin excepción `UnboundLocalError`, y test verificando que actualizar un `RegistroPago` sin cambiar `comprobante` no intenta comprimir.

---

### `AUD-BE-08` — Operaciones síncronas pesadas, uploads de 200 MB en RAM, `get_or_create` en GET e hilos daemon sin cierre de DB
- **Identificador:** `AUD-BE-08`
- **Severidad:** Media
- **Archivo y líneas de código:**
  - `backend/core/settings.py` (líneas 236–237: `DATA_UPLOAD_MAX_MEMORY_SIZE = 209715200`, `FILE_UPLOAD_MAX_MEMORY_SIZE = 209715200`)
  - `backend/firma_digital/dep_client.py` (líneas 192–197, timeout 120 s); `backend/firma_digital/client.py` (líneas 271–276, timeout 120 s)
  - `backend/licitaciones/views.py` (líneas 143–200, 393–453); `backend/orden_compra/views.py` (líneas 146–335)
  - `backend/tesoreria/views.py` (líneas 55–100: `pdfplumber` + `openpyxl` síncronos)
  - `backend/solicitudes_reservas/views.py` (líneas 238–241: `ReservaSetting.objects.get_or_create(id=1)` en `list()`)
  - Hilos daemon sin `close_old_connections()`: `backend/licitaciones/views.py:452`, `backend/orden_compra/views.py:335`, `backend/core/emails.py:96`, `backend/notificaciones/services.py:126`, `backend/solicitudes_reservas/emails.py:61, 76, 91`.
  - Ausencia de `DEFAULT_THROTTLE_CLASSES` en `core/settings.py:180-191`.
- **Descripción técnica:** No existe cola asíncrona (Celery/RQ); todas las operaciones intensivas (FirmaGob, Mercado Público con `time.sleep` y `ThreadPoolExecutor`, parsing PDF con `pdfplumber`, exportaciones Excel) bloquean directamente uno de los 3 workers sync. Además, mantener archivos subidos de hasta 200 MB en RAM (`FILE_UPLOAD_MAX_MEMORY_SIZE`) en una instancia de 3,7 GiB crea riesgo de OOM, y los hilos daemon que usan el ORM sin cerrar conexiones pueden filtrar conexiones PostgreSQL.
- **Impacto potencial:** Degradación súbita ante concurrencia de operaciones pesadas, picos de memoria en subidas grandes y posible agotamiento de `max_connections` en PostgreSQL.
- **Nivel de certeza:** Confirmado en código (impacto en incidentes actuales: hipótesis/agravante secundario).
- **Propuesta de corrección:**
  1. Bajar `FILE_UPLOAD_MAX_MEMORY_SIZE` a 2,5–5 MB (Django escribirá archivos mayores a archivo temporal en disco automáticamente sin romper el límite de 200 MB de `DATA_UPLOAD_MAX_MEMORY_SIZE` / Nginx).
  2. Agregar `django.db.close_old_connections()` / `connection.close()` en bloques `finally` de todos los hilos daemon que usen ORM.
  3. Reemplazar `get_or_create(id=1)` en `ReservaSettingViewSet.list()` por `first()` con fallback/caché.
  4. Configurar throttling DRF en endpoints públicos (`AllowAny`) y timeouts razonables en integraciones externas.
- **Riesgos asociados:** Bajo — bajar `FILE_UPLOAD_MAX_MEMORY_SIZE` usa `/tmp`, por lo que debe hacerse después de liberar espacio en disco (actualmente al 86 %).
- **Pruebas necesarias para validar la corrección:** Subir un archivo >5 MB y confirmar que funciona sin incrementar RSS del worker; verificar en tests de hilos daemon el cierre de conexión DB.

---

## 3. Hallazgos de Base de Datos

### `AUD-DB-01` — Ausencia de índices críticos en `SolicitudReserva`, `BloqueoHorario`, `Notificacion` y `AuditLog`
- **Identificador:** `AUD-DB-01`
- **Severidad:** Alta
- **Archivo y líneas de código:**
  - `backend/solicitudes_reservas/models.py` (líneas 29–76, 80–145)
  - `backend/notificaciones/models.py` (líneas 74–110)
  - `backend/core/models.py` (líneas 266–283)
- **Evidencia:** Ninguna migración de `solicitudes_reservas` (`0001`–`0019`) contiene `AddIndex` ni `db_index=True`. `SolicitudReserva` carece de índices en `estado`, `fecha_inicio` y `fecha_fin` pese a `Meta.ordering = ['-fecha_inicio']` y filtros calientes `(estado, fecha_inicio)` y `(estado, fecha_fin)`. `Notificacion` carece de índice compuesto `(usuario, leida, -fecha_creacion)` pese a que `Layout.jsx` consulta `filter(usuario=user, leida=False).order_by('-fecha_creacion')` cada 30 s. `AuditLog` carece de índices en `timestamp` y `model_name`.
- **Impacto potencial:** Sequential scans + sorts repetitivos en PostgreSQL en cada ciclo de polling y en cada filtro de calendario, elevando la CPU de PostgreSQL (32,9 %) a medida que crecen las tablas.
- **Nivel de certeza:** Confirmado en código y migraciones.
- **Propuesta de corrección:** Crear migraciones aditivas de índices (`Meta.indexes`):
  - `SolicitudReserva`: índices en `['-fecha_inicio']`, `['estado', 'fecha_inicio']`, `['estado', 'fecha_fin']` y `['recurso', 'fecha_inicio', 'fecha_fin']`.
  - `BloqueoHorario`: índice en `['fecha_inicio', 'fecha_fin']`.
  - `Notificacion`: índice compuesto `['usuario', 'leida', '-fecha_creacion']`.
  - `AuditLog`: índice en `['-timestamp']` y `['model_name', '-timestamp']`.
- **Riesgos asociados:** Bajo — en tablas de miles de filas, `CREATE INDEX` tarda milisegundos; si `AuditLog` tuviera millones de filas, usar `AddIndexConcurrently` (requiere `atomic = False` en la migración).
- **Pruebas necesarias para validar la corrección:** Ejecutar `EXPLAIN ANALYZE` en entorno de staging/local con datos sintéticos verificando `Index Scan` en lugar de `Seq Scan`.

---

### `AUD-DB-02` — `DATABASES` sin `CONN_MAX_AGE` ni `statement_timeout` y `SESSION_SAVE_EVERY_REQUEST = True`
- **Identificador:** `AUD-DB-02`
- **Severidad:** Alta
- **Archivo y líneas de código:** `backend/core/settings.py` (líneas 146–155, 282–283).
- **Evidencia:**
  ```python
  # core/settings.py:146-155 y 282-283
  DATABASES = { 'default': { 'ENGINE': 'django.db.backends.postgresql', ... } } # sin CONN_MAX_AGE ni OPTIONS
  ...
  SESSION_COOKIE_AGE = 1800
  SESSION_SAVE_EVERY_REQUEST = True
  ```
- **Descripción técnica:** Sin `CONN_MAX_AGE`, cada request HTTP abre y cierra una conexión TCP/PostgreSQL nueva (costoso bajo polling de 30 s y ráfagas). Sin `statement_timeout`, una query anómala puede ejecutarse indefinidamente. `SESSION_SAVE_EVERY_REQUEST = True` fuerza escrituras a `django_session` en cada request que incluya cookie `sessionid`.
- **Impacto potencial:** Overhead innecesario de CPU/conexiones en PostgreSQL y falta de protección ante queries descontroladas.
- **Nivel de certeza:** Confirmado en código (`SESSION_SAVE_EVERY_REQUEST` afecta solo a clientes con cookie de sesión).
- **Propuesta de corrección:**
  1. Configurar `CONN_MAX_AGE = 60` y `CONN_HEALTH_CHECKS = True` (con 3–6 workers/threads y `max_connections = 100`, el consumo máximo de conexiones es mínimo y seguro).
  2. Configurar `OPTIONS: {'connect_timeout': 5, 'options': '-c statement_timeout=30000'}` (30 s, ajustable si existe algún reporte pesado).
  3. Evaluar desactivar `SESSION_SAVE_EVERY_REQUEST` si la SPA usa exclusivamente JWT.
- **Riesgos asociados:** Bajo — verificar que ninguna migración o reporte legítimo exceda `statement_timeout` (para management commands se puede omitir o elevar).
- **Pruebas necesarias para validar la corrección:** Verificar reutilización de conexiones en `pg_stat_activity` y confirmar que una query `SELECT pg_sleep(35)` se cancela a los 30 s.

---

### `AUD-DB-03` — `select_for_update()` retenido durante SMTP síncrono y `audit_pre_save` global
- **Identificador:** `AUD-DB-03`
- **Severidad:** Media
- **Archivo y líneas de código:**
  - `backend/notificaciones/services.py` (líneas 545–570) y `backend/notificaciones/handlers.py` (línea 122)
  - `backend/core/audit_signals.py` (líneas 191–263)
- **Evidencia:** `ejecutar_jobs_vencidos()` mantiene `with transaction.atomic():` + `JobProgramado.objects.select_for_update()` mientras ejecuta handlers que envían correos SMTP síncronos (`async_email=False`). Por otro lado, `audit_pre_save` hace un `SELECT` extra en cada `UPDATE` y `audit_post_save`/`post_delete` inserta en `core_auditlog`.
- **Impacto potencial:** Retención prolongada de locks en `JobProgramado` ante latencia SMTP y crecimiento acelerado de `core_auditlog` (impactando disco).
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:** Liberar la transacción de `JobProgramado` antes de ejecutar I/O externo (patrón *claim-then-run*) y establecer política de retención/purga para `core_auditlog`.
- **Riesgos asociados:** Bajo — asegurar que un job no se ejecute dos veces si falla a mitad de camino (marcar estado `EN_PROGRESO` con timestamp).
- **Pruebas necesarias para validar la corrección:** Test unitario de `ejecutar_jobs_vencidos()` verificando que el envío de correo ocurre fuera del bloque `transaction.atomic()`.

---

### `AUD-DB-04` — PostgreSQL 16 con configuración por defecto sin tuning ni slow query logging
- **Identificador:** `AUD-DB-04`
- **Severidad:** Media
- **Archivo y líneas de código:** `docker-compose.yml` (líneas 2–16).
- **Evidencia:** Servicio `db` usa `postgres:16-alpine` sin `command:` ni `postgresql.conf` personalizado (`shared_buffers=128MB`, `work_mem=4MB`, `log_min_duration_statement=-1`).
- **Impacto potencial:** Sin visibilidad de queries lentas ni contención de locks, y uso subóptimo de memoria en la instancia de 3,7 GiB.
- **Nivel de certeza:** Confirmado en configuración.
- **Propuesta de corrección:** Añadir parámetros conservadores para host de 3,7 GiB (`shared_buffers=512MB`, `effective_cache_size=1536MB`, `work_mem=8MB`, `log_min_duration_statement=500`, `log_lock_waits=on`).
- **Riesgos asociados:** Bajo — requiere reinicio controlado de `sgaf_db_prod` en ventana de mantenimiento.
- **Pruebas necesarias para validar la corrección:** Verificar `SHOW shared_buffers;` y `SHOW log_min_duration_statement;` tras reinicio en staging.

---

## 4. Hallazgos de Infraestructura

### `AUD-INF-01` — Gunicorn con 3 workers `sync`, timeout desalineado con Nginx y sin reciclaje de memoria
- **Identificador:** `AUD-INF-01`
- **Severidad:** Crítica
- **Archivo y líneas de código:** `docker/backend.Dockerfile` (líneas 20, 28).
- **Evidencia:**
  ```dockerfile
  RUN pip install gunicorn dj-database-url python-decouple
  ...
  CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120", "core.wsgi:application"]
  ```
- **Descripción técnica:** Solo 3 peticiones simultáneas pueden ejecutarse en todo el backend (`--worker-class sync` implícito). Cuando 3 requests lentos ocupan los workers, todo el sistema se bloquea. Además: `--timeout 120` excede el default de 60 s de Nginx (Nginx ya devolvió 504 mientras el worker sigue desperdiciando CPU otros 60 s); falta `--max-requests` / `--max-requests-jitter` (sin reciclaje contra leaks de memoria); falta `--preload` (triplica la memoria base de Django + pandas/numpy); y no hay `--access-logfile -` con `%(L)s`.
- **Impacto potencial:** Nula tolerancia a ráfagas o requests lentos concurrentes; crecimiento sostenido de RAM (~862 MiB) y opacidad ante latencias.
- **Nivel de certeza:** Confirmado en código.
- **Propuesta de corrección:**
  1. Cambiar a `--worker-class gthread --workers 2 --threads 4` (8 slots concurrentes con menor huella base de RAM que 3 procesos completos en EC2 de 3,7 GiB; validar thread-safety de `documentos/renderer.py` — ya usa `_pw_lock` y `_pdf_executor` — y `thread_local.py`).
  2. Agregar `--max-requests 1000 --max-requests-jitter 100 --graceful-timeout 30 --keep-alive 5`.
  3. Alinear `--timeout 65` con Nginx (`proxy_read_timeout 65s`, o 120 s solo en rutas específicas de Firma/Mercado Público).
  4. Habilitar `--access-logfile - --error-logfile -` con formato que incluya `%(L)s`.
- **Riesgos asociados:** Medio — pasar a `gthread` requiere verificar que no existan globales mutables no thread-safe en vistas críticas (y `--preload` debe probarse con cuidado respecto a conexiones DB creadas al importar; `orden_compra/apps.py` no abre hilos en Gunicorn, pero se recomienda probar en staging primero).
- **Pruebas necesarias para validar la corrección:** Pruebas de concurrencia local (10 requests simultáneos mixtos: reservas + notificaciones + PDF) verificando cero errores 500/504 y reciclaje limpio de workers.

---

### `AUD-INF-02` — Nginx sin `proxy_buffers`, sin `gzip`, `Connection: 'upgrade'` y sin timeouts ni rate limiting
- **Identificador:** `AUD-INF-02`
- **Severidad:** Alta
- **Archivo y líneas de código:** `docker/nginx/nginx.conf` (líneas 4, 29–55).
- **Evidencia:**
  ```nginx
  location /api/ {
      proxy_pass http://backend:8000/api/;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection 'upgrade'; # rompe keepalive HTTP normal
      proxy_set_header Host $host;
      ... # sin proxy_read_timeout, sin proxy_buffers, sin gzip, sin X-Forwarded-Proto
  }
  ```
- **Descripción técnica:**
  - Sin `proxy_buffers`: cualquier respuesta >32 KB se escribe a disco (`/var/cache/nginx/proxy_temp/`), causando la advertencia observada en producción.
  - Sin `gzip`: los JSON (767 KB) se transfieren sin comprimir (~8–10x más grandes).
  - `Connection 'upgrade'` fijo impide reutilización de conexiones keepalive hacia Gunicorn.
  - Sin `proxy_read_timeout` explícito (default 60 s desalineado con Gunicorn 120 s).
  - Sin `X-Forwarded-Proto $scheme`, sin `limit_req` en endpoints públicos (`AllowAny`), sin `Cache-Control` en `/static/` ni `/assets/`, y sin `$request_time`/`$upstream_response_time` en logs.
- **Impacto potencial:** Escrituras innecesarias al disco al 86 %, mayor latencia de transferencia, más 499/504 y vulnerabilidad ante ráfagas.
- **Nivel de certeza:** Confirmado en configuración.
- **Propuesta de corrección:**
  1. Habilitar `gzip on;` (`application/json`, `text/css`, `application/javascript`, `image/svg+xml`).
  2. Configurar `proxy_buffer_size 16k; proxy_buffers 16 16k; proxy_busy_buffers_size 32k;` (256 KB en RAM, suficiente tras acotar `solicitudes/`).
  3. Definir `upstream backend_app { server backend:8000; keepalive 16; }` y usar `proxy_set_header Connection "";` (o mapa `$connection_upgrade`).
  4. Alinear `proxy_connect_timeout 10s; proxy_send_timeout 65s; proxy_read_timeout 65s;` (con `location` dedicado de 125 s solo para `/api/firma/` o `/api/licitaciones/` si se requiere).
  5. Agregar `proxy_set_header X-Forwarded-Proto $scheme;`, `limit_req_zone` conservador para proteger contra ráfagas, `expires 30d` en `/assets/` y `log_format` con `$request_time` y `$upstream_response_time`.
- **Riesgos asociados:** Bajo — validar que `nginx -t` pase y que los endpoints de Firma/Mercado Público no se corten prematuramente.
- **Pruebas necesarias para validar la corrección:** `nginx -t`, verificar header `Content-Encoding: gzip` en respuestas JSON y ausencia de warnings `buffered to a temporary file` en `error.log`.

---

### `AUD-INF-03` — Riesgo crítico de disco lleno (14 GB al 86 %) y ausencia de límites de recursos en Docker
- **Identificador:** `AUD-INF-03`
- **Severidad:** Alta
- **Archivo y líneas de código:**
  - `docker-compose.yml` (líneas 1–87: sin `logging:`, sin `mem_limit`/`cpus`/`deploy.resources`)
  - `scripts/deploy.sh` (líneas 50–60: backups `.sql` sin comprimir ni rotar; línea 79: `--build` sin `docker image prune`)
  - `services/firma-dep/src/security/audit-log.service.ts` (líneas 13–25: `appendFile` sin rotación)
  - `scripts/cleanup_expired_data.sh:9` y `scripts/enviar_recordatorios_diarios.sh:9` (logs `>>` sin rotación)
- **Evidencia:** Ningún servicio en `docker-compose.yml` declara `logging` (`max-size`/`max-file`) ni límites de RAM/CPU.
- **Descripción técnica:** En un disco pequeño de 14 GB al 86 % (~1,9 GB libres), el crecimiento sin límite de logs `json-file`, imágenes Docker anteriores (con Chromium), backups `.sql` sin comprimir y `media/` amenaza con llenar el 100 % del disco y tumbar PostgreSQL y Docker. Asimismo, sin límites de RAM en un EC2 de 3,7 GiB, un pico de Chromium + backend puede provocar OOM kill de PostgreSQL.
- **Impacto potencial:** Caída total y persistente del sistema por disco lleno (`ENOSPC`) o OOM killer.
- **Nivel de certeza:** Confirmado en configuración (distribución exacta de los 14 GB en EC2 es hipótesis pendiente de verificación con `du`/`docker system df`).
- **Propuesta de corrección:**
  1. Configurar `logging: { driver: json-file, options: { max-size: "10m", max-file: "3" } }` en los 4 servicios de `docker-compose.yml`.
  2. Definir `mem_limit` / `cpus` acordes a 3,7 GiB RAM (ej. `backend`: 1,4 GB, `db`: 1 GB, `firma-dep`: 384 MB, `frontend`: 256 MB, dejando margen al SO).
  3. Comprimir con `gzip` y rotar los backups en `scripts/deploy.sh`, y añadir rotación (`logrotate`) para `firma-dep-audit.log` y logs de cron.
  4. Realizar limpieza controlada de imágenes/caché Docker (`docker image prune`, `docker builder prune`) tras verificar uso real en EC2.
- **Riesgos asociados:** Medio — fijar `mem_limit` demasiado bajo en `backend` sin corregir antes `AUD-BE-06` (Playwright) y `AUD-BE-08` (uploads en RAM) podría provocar reinicios por OOM. Aplicar límites tras estabilizar memoria.
- **Pruebas necesarias para validar la corrección:** Verificar con `docker inspect` los límites y opciones de logging; monitorear `docker stats` bajo carga normal durante 48 h.

---

### `AUD-INF-04` — Ausencia de `healthcheck` en `backend` y `frontend`
- **Identificador:** `AUD-INF-04`
- **Severidad:** Media
- **Archivo y líneas de código:** `docker-compose.yml` (líneas 50–85).
- **Evidencia:** Solo `db` y `firma-dep` tienen `healthcheck`. `frontend` usa `depends_on: - backend` sin `condition: service_healthy`.
- **Impacto potencial:** Docker no detecta si `backend` queda congelado ni espera a que Gunicorn esté listo antes de levantar Nginx (generando 502 durante despliegues).
- **Nivel de certeza:** Confirmado en configuración.
- **Propuesta de corrección:** Exponer `/api/health/` liviano en Django y configurar `healthcheck` en `backend` y `frontend`, actualizando `depends_on` con `condition: service_healthy`.
- **Riesgos asociados:** Bajo — asegurar que el healthcheck tenga timeout corto (3–5 s) y no ejecute queries pesadas.
- **Pruebas necesarias para validar la corrección:** `docker compose ps` mostrando estado `(healthy)` en los 4 contenedores.

---

### `AUD-INF-05` — Ausencia de observabilidad, logging estructurado y métricas de latencia
- **Identificador:** `AUD-INF-05`
- **Severidad:** Media
- **Archivo y líneas de código:** `backend/core/settings.py` (sin `LOGGING`), `docker/nginx/nginx.conf` (sin `log_format` con tiempos), `docker/backend.Dockerfile:28` (sin `--access-logfile`), `backend/solicitudes_reservas/views.py:147-150` (`print()` de debug).
- **Impacto potencial:** Dificulta diagnosticar rápidamente qué endpoint, query o worker causa degradación en producción y retrasa la detección temprana de regresiones.
- **Nivel de certeza:** Confirmado en código y configuración.
- **Propuesta de corrección:**
  1. Configurar `LOGGING` en `core/settings.py` enviando warnings/errores a `stdout` en formato estructurado y remover `print()` de debug.
  2. Registrar `$request_time` y `$upstream_response_time` en Nginx y `%(L)s` en Gunicorn.
  3. Habilitar `log_min_duration_statement = 500` en PostgreSQL.
- **Riesgos asociados:** Mínimo — combinar siempre con rotación de logs (`AUD-INF-03`) para no agravar el uso de disco.
- **Pruebas necesarias para validar la corrección:** Confirmar en `docker compose logs` que aparecen tiempos de respuesta en Nginx/Gunicorn y errores estructurados en Django.
