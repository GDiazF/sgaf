# Plan de Correcciones Priorizado — Estabilidad y Rendimiento SGAF

**Principio rector:** Priorizar la **estabilidad inmediata del sistema** con cambios acotados, verificables y de bajo riesgo, evitando refactorizaciones innecesarias o alteraciones a funcionalidades existentes. **Ninguna fase se ejecutará hasta recibir aprobación explícita.**

---

## Fase 0 — Verificación No Invasiva en Producción (Pre-despliegue)

*Objetivo: confirmar las 2 hipótesis cuantitativas y proteger el disco al 86 % antes de cualquier despliegue.*

1. **Inspección de solo lectura en EC2 (operador):**
   - Medir distribución real de disco (`df -h`, `du -xh --max-depth=2 /`, `docker system df`, tamaño de `/var/lib/docker/containers/*/*-json.log`, `./docker/postgres_data`, `./media`, `$HOME/sgaf_backups`).
   - Confirmar conteo de filas de `solicitudes_reservas_solicitudreserva`, `notificaciones_notificacion` y `core_auditlog`.
2. **Mitigación preventiva de disco (si supera 85 %):**
   - Archivar/comprimir backups `.sql` antiguos y ejecutar `docker image prune` antes de reconstruir imágenes para evitar `ENOSPC` durante el despliegue de la Fase 1.

---

## Fase 1 (P0) — Eliminación de la Causa Raíz de Caídas (Máximo Impacto, Mínimo Riesgo)

*Objetivo: cortar las ráfagas infinitas de `/reservas`, reducir la latencia de `/api/reservas/solicitudes/` de ~2,3 s a <150 ms y eliminar el 2N+1 del heartbeat cada 30 s.*

| Orden | Hallazgo(s) | Cambio propuesto | Archivos afectados | Riesgo |
|---|---|---|---|---|
| **1.1** | `AUD-FE-01` | Eliminar `currentDate` de deps del `useEffect` deep-link, aplicar `dateParam` una sola vez solo si cambia el día, y mover el `else if (!loading)` fuera de `reservas.length > 0`. | `frontend/src/pages/reservas/ReservasDashboard.jsx` | Bajo |
| **1.2** | `AUD-BE-01` | Añadir `.select_related('recurso', 'solicitante', 'aprobado_por')` en `SolicitudReservaViewSet.get_queryset()`. | `backend/solicitudes_reservas/views.py` | Muy bajo |
| **1.3** | `AUD-BE-02` | Quitar `.delete()` de `SolicitudReservaViewSet.get_queryset()` y usar `.exclude(estado='PENDIENTE', fecha_fin__lt=timezone.now())`; delegar purga física al comando `cleanup_reservas`. | `backend/solicitudes_reservas/views.py` | Bajo |
| **1.4** | `AUD-FE-02` | Enviar `fecha_inicio__gte` y `fecha_inicio__lte` en `ReservasDashboard.jsx` (ventana visible ± margen), quitar `filtroRecurso` de deps de `fetchData`, separar carga de catálogos (`recursos/`, `settings/`) y cargar `HistorialDrawer` bajo demanda. | `frontend/src/pages/reservas/ReservasDashboard.jsx`, `frontend/src/pages/reservas/components/HistorialDrawer.jsx` | Medio |
| **1.5** | `AUD-BE-03` | Añadir `.select_related('tipo').prefetch_related('telefonos')` en `EstablecimientoViewSet`, crear endpoint liviano `/api/health/` y apuntar el check de `Layout.jsx` a `/api/health/`. | `backend/establecimientos/views.py`, `backend/core/urls.py`, `backend/core/views.py`, `frontend/src/components/Layout.jsx` | Muy bajo |
| **1.6** | `AUD-DB-01` | Migración aditiva de índices en `SolicitudReserva`, `BloqueoHorario`, `Notificacion` y `AuditLog`. | `backend/solicitudes_reservas/models.py`, `backend/notificaciones/models.py`, `backend/core/models.py` + migraciones | Bajo |

### Validación de Fase 1
- Tests Django `assertNumQueries` para `SolicitudReservaViewSet` (≤3 queries) y `EstablecimientoViewSet` (≤4 queries).
- Prueba en navegador sobre `/reservas?date=2026-12-28&highlight=1526`: 1 sola carga inicial, payload de `solicitudes/` ~25 KB (vs. 767 KB), 0 bucles al fallar o con ID inexistente.
- Medición en producción/staging: caída de latencia de `/api/reservas/solicitudes/` y desaparición de ráfagas.

---

## Fase 2 (P1) — Resiliencia de Polling, Autenticación, Concurrencia Gunicorn/Nginx y Bug `found`

*Objetivo: eliminar sobrecarga basal, evitar colapsos por solapamiento y alinear timeouts/buffers en toda la cadena.*

| Orden | Hallazgo(s) | Cambio propuesto | Archivos afectados | Riesgo |
|---|---|---|---|---|
| **2.1** | `AUD-FE-03`, `AUD-FE-05` | Introducir hook `useSafePolling` (pausa con `document.hidden`, in-flight guard, `AbortController`) y aplicarlo a `Layout.jsx` (3 polls), `ReservasDashboard.jsx`, `PublicReservas.jsx` y `TicketDetail.jsx`. Limpiar `setTimeout` huérfanos. | `frontend/src/hooks/useSafePolling.js` (nuevo), `Layout.jsx`, `ReservasDashboard.jsx`, `PublicReservas.jsx`, `TicketDetail.jsx` | Bajo |
| **2.2** | `AUD-FE-04` | Configurar `timeout` global (25–30 s) y patrón *single-flight* en el refresh de token `401` de `api.js`. | `frontend/src/api.js`, `frontend/src/pages/reservas/public/publicApi.js` | Bajo |
| **2.3** | `AUD-BE-04` | Evitar doble `JWTAuthentication().authenticate()` en `AuditRequestMiddleware` para métodos de lectura (`GET`/`HEAD`/`OPTIONS`). | `backend/core/audit_middleware.py` | Bajo |
| **2.4** | `AUD-BE-05` | Optimizar `notificaciones/services.py` para usar `prefetch_related` sin `.exists()` y evitar materializar todos los usuarios en memoria. | `backend/notificaciones/services.py` | Bajo |
| **2.5** | `AUD-BE-07` | Corregir `UnboundLocalError: found` en `pdf_utils.py` (usar `shutil.which` cacheado + timeout) y añadir guarda `if created:` / cambio real de archivo en `core/signals.py`. | `backend/core/utils/pdf_utils.py`, `backend/core/signals.py` | Muy bajo |
| **2.6** | `AUD-DB-02` | Configurar `CONN_MAX_AGE = 60`, `CONN_HEALTH_CHECKS = True` y `statement_timeout = 30000` en `DATABASES`. | `backend/core/settings.py` | Bajo |
| **2.7** | `AUD-INF-01`, `AUD-INF-02` | Ajustar Gunicorn (`--worker-class gthread --workers 2 --threads 4 --max-requests 1000 --max-requests-jitter 100 --timeout 65 --access-logfile -`) y Nginx (`gzip on`, `proxy_buffers`, `upstream` con `keepalive`, `Connection ""`, `X-Forwarded-Proto`, timeouts alineados, `limit_req` en endpoints públicos). | `docker/backend.Dockerfile`, `docker/nginx/nginx.conf` | Medio |

### Validación de Fase 2
- `nginx -t` y verificación de `Content-Encoding: gzip` + ausencia de `buffered to a temporary file`.
- Prueba de concurrencia local (10 requests simultáneos) y verificación de pestaña oculta (0 requests en background).
- Test unitario de `compress_pdf()` sin Ghostscript y verificación de 1 sola consulta `auth_user` por `GET`.

---

## Fase 3 (P2) — Sostenibilidad Operativa, Memoria, Disco y Observabilidad

*Objetivo: evitar futuros incidentes por disco lleno, fugas de RAM/Playwright y falta de visibilidad.*

| Orden | Hallazgo(s) | Cambio propuesto | Archivos afectados | Riesgo |
|---|---|---|---|---|
| **3.1** | `AUD-BE-06` | Cerrar `_pw_runtime.stop()` junto con `_pw_browser.close()` dentro del hilo `_pdf_executor` tras 60–120 s de idle; ajustar `wait_until='load'`. | `backend/documentos/renderer.py` | Medio |
| **3.2** | `AUD-BE-08`, `AUD-DB-03` | Bajar `FILE_UPLOAD_MAX_MEMORY_SIZE` a 5 MB (tras liberar disco), cerrar conexiones DB en hilos daemon (`finally`), quitar `get_or_create` en `ReservaSettingViewSet.list()`, sacar SMTP de `transaction.atomic()` en `ejecutar_jobs_vencidos()`. | `core/settings.py`, `solicitudes_reservas/views.py`, `notificaciones/services.py`, hilos daemon | Bajo |
| **3.3** | `AUD-INF-03`, `AUD-INF-04` | Añadir rotación `json-file` (`10m` x 3), `healthcheck` en `backend`/`frontend` y límites `mem_limit`/`cpus` en `docker-compose.yml`; comprimir/rotar backups en `scripts/deploy.sh` y rotar logs de `firma-dep`/cron. | `docker-compose.yml`, `scripts/deploy.sh` | Medio |
| **3.4** | `AUD-DB-04`, `AUD-INF-05` | Configurar `LOGGING` en Django, `log_format` con `$upstream_response_time` en Nginx, tuning + `log_min_duration_statement=500` en PostgreSQL y remover `print()` de debug. | `backend/core/settings.py`, `docker/nginx/nginx.conf`, `docker-compose.yml`, `backend/solicitudes_reservas/views.py` | Bajo |

---

## Estrategia de Rollback y Despliegue Seguro

- **Despliegue incremental por fase:** No mezclar las 3 fases en un solo despliegue. Desplegar Fase 1 primero y observar 24–48 h de estabilidad en producción antes de avanzar a Fase 2 y Fase 3.
- **Migraciones 100 % aditivas:** Los índices de `AUD-DB-01` no modifican esquema ni datos, permitiendo rollback instantáneo del código (`git checkout`) sin pérdida de datos.
- **Validación de límites de memoria (`AUD-INF-03`):** Solo activar `mem_limit` en Fase 3 después de observar el pico real de `docker stats` con Fase 1 y Fase 2 en ejecución.

---

*Estado actual: **Esperando aprobación explícita** del usuario antes de modificar cualquier archivo de código o configuración.*
