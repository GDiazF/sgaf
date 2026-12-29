# Diagnóstico Técnico — Auditoría Crítica de Estabilidad y Rendimiento del SGAF

**Fecha:** 2026-12-28  
**Alcance:** Auditoría estática de solo lectura del código fuente y configuración del repositorio `sgaf` (Frontend React/Vite, Backend Django/DRF/Gunicorn, Base de Datos PostgreSQL 16 e Infraestructura Docker/Nginx).  
**Restricciones respetadas:** No se modificó código funcional, no se realizaron conexiones ni pruebas contra producción, ni se alteraron dependencias o base de datos.

---

## 1. Resumen del Incidente en Producción

En producción (AWS EC2 con 3,7 GiB RAM y disco de 14 GB al 86 %, 4 contenedores Docker: `sgaf_backend_prod`, `sgaf_frontend_prod`, `sgaf_db_prod`, `sgaf_firma_dep`), el sistema sufre episodios recurrentes de indisponibilidad temporal de varios minutos que se recuperan espontáneamente sin reiniciar contenedores:

- **Saturación de CPU concentrada en Python/Backend:** CPU general al 100 %, backend al 160,93 %, PostgreSQL al 32,90 %. Los 3 workers síncronos de Gunicorn (`--workers 3 --timeout 120`) aparecen en estado ejecutable (`Rl`).
- **Sin cuello de botella de disco ni bloqueos DB observados:** Sin esperas significativas de I/O en `vmstat` ni consultas bloqueadas en PostgreSQL durante la captura.
- **Saturación de cola en Gunicorn:** Nginx continúa sirviendo estáticos, pero las solicitudes directas al backend exceden 5 segundos y aparecen errores recurrentes **HTTP 504** (`upstream timed out while reading response header from upstream`) y **HTTP 499**.
- **Anomalías en el módulo de reservas:**
  - Ráfagas repetidas desde `/reservas?date=2026-12-28&highlight=1526` hacia `/api/reservas/solicitudes/`, `bloqueos/`, `recursos/`, `settings/`, `/api/notificaciones/fuentes-vivas/` y `/api/establecimientos/?limit=1`.
  - Actualización periódica cada ~30 segundos.
  - `/api/reservas/solicitudes/` demora ~2,2–2,36 s en operación normal, devuelve **767.648 bytes** sin filtros de fecha (vs. **~24.281 bytes** con filtro) y provoca advertencias de Nginx por buffering temporal en disco.
- **Otros síntomas observados:** Procesos hijos del driver de Playwright vivos por horas en cada worker de Gunicorn (~862 MiB RAM en backend) y error en logs `Error in auto-compression for Pago Comprobante 4687: cannot access local variable 'found' where it is not associated with a value`.

---

## 2. Mecanismo Causal Confirmado (Cadena de Falla)

La auditoría confirma que los episodios de indisponibilidad **no son producto de un único fallo aislado**, sino de la **convergencia determinista de tres defectos críticos confirmados en código** sobre una arquitectura de **3 workers síncronos**:

```mermaid
flowchart TD
    A["Usuario abre /reservas?date=...&highlight=...<br/>(clic en notificación)"] --> B["AUD-FE-01: Bucle infinito en ReservasDashboard.jsx<br/>currentDate en deps + new Date() en cada render"]
    P["Polling 30s sin visibilityState ni in-flight guard<br/>(Layout.jsx x3 + Reservas x4 = 7 req/30s por pestaña)"] --> C
    B -->|"Ráfagas continuas de 4 endpoints"| C["GET /api/reservas/solicitudes/ SIN filtro de fecha<br/>(AUD-FE-02 + AUD-BE-01)"]
    C --> D["Backend Django/DRF:<br/>1. DELETE expiradas en GET sin índice ni fast-delete (AUD-BE-02)<br/>2. Toda la tabla histórica sin paginar (~767 KB)<br/>3. Problema 2N+1 (recurso + solicitante): ~3.000-3.800 queries/req"]
    D --> E["3 Workers Sync de Gunicorn saturados al 100% CPU (estado Rl)<br/>(~2,2-2,36 s/req en reposo; decenas de segundos en concurrencia)"]
    E --> F["Cola de Gunicorn bloqueada: requests directos >5s<br/>Nginx corta a los 60s -> HTTP 504 / cliente aborta -> HTTP 499<br/>(AUD-INF-01 + AUD-INF-02)"]
    F --> G["Recuperación espontánea:<br/>Al cerrarse la pestaña o completarse el deep-link,<br/>cesa la ráfaga y los 3 workers vacían la cola"]
```

### Correlación punto por punto con la evidencia de producción

| Evidencia en producción | Explicación técnica verificada en código | Certeza |
|---|---|---|
| **Ráfagas desde `/reservas?date=2026-12-28&highlight=1526`** | En `frontend/src/pages/reservas/ReservasDashboard.jsx:277-336`, el `useEffect` de deep-link incluye `currentDate` en su array de dependencias (sin leerlo) y ejecuta `setCurrentDate(new Date(...))` en cada render mientras `loading === true` o `reservas.length === 0`. Como cada `new Date(...)` crea una nueva referencia, reactiva tanto este efecto como el efecto de carga `L242-246` (`[currentDate, viewMode, filtroRecurso]`), generando un **bucle infinito de renders y peticiones HTTP** (4 endpoints por iteración). Además, si `reservas` está vacío o falla con 504, la rama de salida `else if (!loading)` en `L325` es inalcanzable. | **Confirmado** |
| **767.648 bytes sin filtro vs. 24.281 bytes con filtro** | `ReservasDashboard.jsx:210` llama a `api.get('reservas/solicitudes/')` **sin filtros de fecha** (a diferencia de `PublicReservas.jsx:122-124`, que sí envía `fecha_inicio__gte` y `fecha_inicio__lte`). En el backend, `SolicitudReservaViewSet` (`backend/solicitudes_reservas/views.py:40, 62-80`) desactiva la paginación (`pagination_class = None`) y devuelve `SolicitudReserva.objects.all()` completo para cualquier usuario autenticado. | **Confirmado** |
| **2,2–2,36 s por request y CPU Backend 160,93 % en estado `Rl` (sin bloqueos PG ni I/O wait)** | `SolicitudReservaViewSet.get_queryset()` no usa `select_related('recurso', 'solicitante')`, pero `SolicitudReservaSerializer` (`serializers.py:12-13, 26-30`) accede a `obj.recurso.nombre` y `obj.solicitante` en cada fila (**problema 2N+1**). Para ~1.500–1.900 registros (~767 KB), **un solo GET ejecuta ~3.000–3.800 consultas SQL** + hidratación ORM + serialización DRF en Python. PostgreSQL resuelve rápido las lookups por PK desde memoria (32,9 % CPU, sin locks ni I/O wait), mientras los 3 workers Python queman CPU al 100 % (`Rl`). | **Confirmado** (volumen exacto de filas es estimación por tamaño de payload) |
| **Recuperación espontánea sin reinicio** | Cuando el usuario cierra la pestaña con `?date=...&highlight=...`, navega a otra ruta o logra resolver el `highlight` tras vaciarse la cola, la ráfaga cesa. Al no haber deadlock permanente en DB ni caída del proceso master de Gunicorn, los 3 workers terminan las peticiones en vuelo y el servicio se normaliza solo. | **Confirmado** (mecanismo) / **Hipótesis** (evento exacto que cortó cada incidente) |
| **HTTP 504 (`upstream timed out`) y HTTP 499** | Gunicorn solo atiende **3 solicitudes simultáneas** (`--workers 3`, sync, `--timeout 120` en `docker/backend.Dockerfile:28`). Nginx (`docker/nginx/nginx.conf:29-39`) no configura timeouts (usa default **60 s**). Bajo ráfaga, los 3 workers quedan saturados >60 s, Nginx corta con `504` (mientras el worker sigue ocupado hasta 120 s) y las peticiones abortadas por el cliente/polling registran `499`. | **Confirmado** |
| **Advertencia de Nginx por buffering temporal en disco** | `docker/nginx/nginx.conf` no configura `proxy_buffers` ni `proxy_buffer_size` (defaults ~32 KB en RAM). Toda respuesta >32 KB (como los 767 KB de `solicitudes/` sin `gzip`) desborda RAM y se escribe a `/var/cache/nginx/proxy_temp/`. | **Confirmado** |
| **Actualización periódica cada ~30 s + ráfagas a `fuentes-vivas/` y `establecimientos/?limit=1`** | `Layout.jsx` mantiene **3 `setInterval(30000)` globales** (`notificaciones/fuentes-vivas/`, `notificaciones/`, `establecimientos/?limit=1`) y `ReservasDashboard.jsx` / `PublicReservas.jsx` agregan **4 requests cada 30 s**, sin `visibilityState`, sin in-flight guard ni `AbortController`. Además, `EstablecimientoViewSet` usa `PageNumberPagination(page_size=1000)`, **ignorando `?limit=1`** y devolviendo **todos los establecimientos con 2N+1** cada 30 s por pestaña. | **Confirmado** |
| **Drivers de Playwright vivos por horas y ~862 MiB RAM en backend** | `backend/documentos/renderer.py:1502-1579` cierra únicamente Chromium (`_pw_browser.close()`) tras 300 s de inactividad, pero **nunca detiene `_pw_runtime`** (`sync_playwright().start()`). Sin `--max-requests` en Gunicorn, el proceso hijo Node.js del driver vive indefinidamente en cada worker. Sumado a 3 workers con stack pesado sin `--preload` y `FILE_UPLOAD_MAX_MEMORY_SIZE = 200 MB`, explica la memoria base elevada (~862 MiB). | **Confirmado** (causa de persistencia del driver) / **Hipótesis** (no es causa primaria del CPU 160 %, aunque puede bloquear workers sync hasta 90 s si coinciden PDFs) |
| **Error `cannot access local variable 'found'` en Pago Comprobante** | En `backend/core/utils/pdf_utils.py:41-49`, `found` solo se asigna si `glob.glob(...)` encuentra Ghostscript en rutas de Windows. Como `docker/backend.Dockerfile` no instala `ghostscript`, `found` nunca se inicializa y línea 49 lanza `UnboundLocalError`, capturado por `core/signals.py:22-23` en cada `save()` (incluso updates sin cambio de archivo). | **Confirmado** (bug real, sin relación causal directa con los incidentes de CPU actuales) |

---

## 3. Separación Explícita: Hallazgos Confirmados vs. Hipótesis vs. Recomendaciones

### 3.1 Hallazgos Confirmados (Verificados en Código y Configuración)
1. **Bucle infinito de renders/fetches en `/reservas?date=...&highlight=...`** (`ReservasDashboard.jsx:242-246, 277-336`).
2. **Carga sin filtro de fecha en `ReservasDashboard.jsx:210`** + **sin paginación** + **2N+1** en `SolicitudReservaViewSet` (`solicitudes_reservas/views.py:40, 62-80`; `serializers.py:12-30`).
3. **`DELETE` ejecutado en cada `GET /api/reservas/solicitudes/`** sin índices y con `audit_post_delete` global que impide *fast-delete* (`solicitudes_reservas/views.py:66`; `core/audit_signals.py:245-263`).
4. **Polling de 30 s sin `visibilityState`, sin in-flight guard ni `AbortController`** en `Layout.jsx` (3 timers) y `ReservasDashboard.jsx` / `PublicReservas.jsx` (4 endpoints).
5. **`/api/establecimientos/?limit=1` ignora `limit=1`** (`LargeResultsSetPagination` con `page_size=1000`) y ejecuta **2N+1** (`tipo`, `telefonos`) en cada heartbeat de 30 s (`establecimientos/views.py:15-22`, `pagination.py:3-6`).
6. **Doble verificación JWT + doble query `auth_user`** en el 100 % de requests API por `AuditRequestMiddleware` (`core/audit_middleware.py:14-33`).
7. **Ausencia de índices** en `SolicitudReserva` (`estado`, `fecha_inicio`, `fecha_fin`), `Notificacion` (`usuario`, `leida`, `fecha_creacion`) y `AuditLog` (`timestamp`).
8. **Sin `CONN_MAX_AGE` ni `statement_timeout`** en `DATABASES` (`core/settings.py:146-155`).
9. **Gunicorn con solo 3 workers `sync`**, timeout 120 s desalineado con Nginx (60 s), sin `--max-requests`, `--preload` ni logs de latencia (`docker/backend.Dockerfile:28`).
10. **Nginx sin `proxy_buffers`, sin `gzip`, sin `proxy_read_timeout`, con `Connection: 'upgrade'` rompiendo keepalive** (`docker/nginx/nginx.conf:29-39`).
11. **Driver `_pw_runtime` de Playwright nunca cerrado en idle** (`documentos/renderer.py:1502-1579`) y `render_pdf_bytes()` bloqueando worker sync hasta 90 s (`L1716`).
12. **`UnboundLocalError: found`** en `core/utils/pdf_utils.py:49` invocado síncronamente desde `post_save` (`core/signals.py:15-64`).
13. **Falta de rotación de logs Docker/firma-dep/cron, backups `.sql` sin rotar ni comprimir en `scripts/deploy.sh`, falta de `mem_limit`/`cpus` y falta de `healthcheck` en `backend`/`frontend`**.

### 3.2 Hipótesis (Requieren Validación en Vivo Antes o Después de Mitigar)
1. **Volumen exacto de la tabla `SolicitudReserva`:** Se estima en ~1.500–1.900 filas a partir del tamaño de respuesta (767 KB / ~400–500 B por fila), pero debe confirmarse con un `SELECT count(*)`.
2. **Distribución exacta del 86 % de disco (14 GB):** El código confirma múltiples fuentes sin rotación (logs `json-file` de Docker, imágenes/caché de Docker con Chromium, `firma-dep-audit.log`, backups `.sql` en `$HOME/sgaf_backups`, `media/`, `postgres_data`), pero la proporción exacta de cada una requiere `du`/`docker system df` en el host.
3. **Participación secundaria de Playwright/PDFs o Mercado Público en incidentes puntuales:** Aunque el patrón de `/reservas` explica completamente los incidentes descritos, la generación síncrona de PDFs (hasta 90 s) o consultas a Mercado Público/FirmaGob (hasta 120 s) puede disparar episodios similares de HTTP 504 si coinciden 3 solicitudes simultáneas.
4. **Efecto de `SESSION_SAVE_EVERY_REQUEST = True`:** Solo impacta si los clientes envían cookie `sessionid` junto al Bearer JWT (por ejemplo, usuarios staff que también ingresan a `/admin/`).

### 3.3 Resumen de Recomendaciones Estratégicas
1. **Cortar de inmediato el amplificador de tráfico y CPU (Fase 1 — P0):** Corregir el bucle deep-link de `ReservasDashboard.jsx`, aplicar filtro de ventana de fechas en `ReservasDashboard.jsx` y acotar/optimizar `SolicitudReservaViewSet` (`select_related`, remover `DELETE` del `GET`, agregar índices), y corregir el heartbeat de `Layout.jsx` + `EstablecimientoViewSet`.
2. **Endurecer concurrencia, polling y red (Fase 2 — P1):** Añadir guardas a todos los `setInterval` (`visibilityState`, in-flight guard, `AbortController`), eliminar la doble autenticación JWT en `AuditRequestMiddleware`, habilitar `CONN_MAX_AGE`, alinear Gunicorn/Nginx (`gzip`, `proxy_buffers`, `keepalive`, timeouts, `--max-requests`), y corregir el bug `found` en `pdf_utils.py`.
3. **Sostenibilidad operativa (Fase 3 — P2):** Cerrar `_pw_runtime` de Playwright en idle, configurar rotación de logs y limpieza de backups/imágenes (para bajar el disco del 86 %), agregar límites de recursos, `healthcheck`s y observabilidad básica (`LOGGING` Django, `$upstream_response_time` Nginx, `log_min_duration_statement` PostgreSQL).

---

*Ver detalle exhaustivo por hallazgo en [HALLAZGOS.md](./HALLAZGOS.md) y hoja de ruta priorizada en [PLAN-DE-CORRECCIONES.md](./PLAN-DE-CORRECCIONES.md).*
