#!/usr/bin/env bash
# Despliegue / actualización automatizada para servidor Cloud (dominio fijo, SSL en host, multiusuario).
# A diferencia de deploy.sh, NO ejecuta sync_env_network.sh para no sobrescribir
# SGAF_PUBLIC_URL, FRONTEND_URL, CORS, CSRF ni los permisos 660 de .env.
#
# Uso:
#   ./scripts/deploy_cloud.sh                   # build completo + migrate + collectstatic + limpieza caché
#   ./scripts/deploy_cloud.sh --backup          # respaldo SQL comprimido antes de desplegar
#   ./scripts/deploy_cloud.sh --quick --backup  # sin rebuild (reinicia backend y frontend)
#   ./scripts/deploy_cloud.sh --frontend --backup # rebuild solo de frontend + restart backend
#   ./scripts/deploy_cloud.sh --skip-prune      # conserva caché Docker tras el build
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck source=lib/env_file.sh
source "$ROOT/scripts/lib/env_file.sh"

MODE="full"
BACKUP=false
SKIP_PRUNE=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --quick)
      if [[ "$MODE" == "frontend" ]]; then
        echo "ERROR: No combine --quick y --frontend." >&2
        exit 1
      fi
      MODE="quick"
      shift
      ;;
    --frontend)
      if [[ "$MODE" == "quick" ]]; then
        echo "ERROR: No combine --quick y --frontend." >&2
        exit 1
      fi
      MODE="frontend"
      shift
      ;;
    --backup)
      BACKUP=true
      shift
      ;;
    --skip-prune)
      SKIP_PRUNE=true
      shift
      ;;
    -h|--help)
      echo "Uso: $0 [--backup] [--quick | --frontend] [--skip-prune]"
      exit 0
      ;;
    *)
      echo "Opción desconocida: $1" >&2
      exit 1
      ;;
  esac
done

echo "=== SGAF deploy cloud (modo: ${MODE}) ==="
if command -v git >/dev/null 2>&1 && [[ -d .git ]]; then
  GIT_BRANCH="$(git branch --show-current 2>/dev/null || echo 'detached')"
  GIT_COMMIT="$(git log -n 1 --oneline 2>/dev/null || echo 'desconocido')"
  echo "  Rama:   ${GIT_BRANCH}"
  echo "  Commit: ${GIT_COMMIT}"
fi

if [[ ! -f .env ]]; then
  echo "ERROR: No existe .env en ${ROOT}. Cree y configure .env antes de desplegar." >&2
  exit 1
fi

if [[ "$BACKUP" == true ]]; then
  echo ">>> Respaldo de base de datos..."
  if [[ -d /opt/sgaf_backups && -w /opt/sgaf_backups ]]; then
    BACKUP_DIR="/opt/sgaf_backups"
  else
    BACKUP_DIR="$HOME/sgaf_backups"
  fi
  mkdir -p "$BACKUP_DIR"
  STAMP="$(date +%Y%m%d_%H%M%S)"
  if docker ps --format '{{.Names}}' | grep -q '^sgaf_db_prod$'; then
    DB_USER_VAL="$(sgaf_env_get .env DB_USER)"
    DB_NAME_VAL="$(sgaf_env_get .env DB_NAME)"
    DB_USER_VAL="${DB_USER_VAL:-sgaf_user}"
    DB_NAME_VAL="${DB_NAME_VAL:-sgaf_db}"
    docker exec sgaf_db_prod pg_dump -U "$DB_USER_VAL" "$DB_NAME_VAL" | gzip -9 \
      > "${BACKUP_DIR}/respaldo_${STAMP}.sql.gz"
    echo "    Guardado: ${BACKUP_DIR}/respaldo_${STAMP}.sql.gz"
    # Retener los últimos 7 respaldos manuales para proteger el espacio en disco
    ls -1t "${BACKUP_DIR}"/respaldo_*.sql* 2>/dev/null | tail -n +8 | xargs -r rm -f
  else
    echo "    Contenedor sgaf_db_prod no está corriendo — omitiendo respaldo." >&2
  fi
fi

echo ">>> Verificando claves nuevas en .env (sin modificar URLs ni secretos)..."
chmod +x scripts/*.sh scripts/lib/*.sh 2>/dev/null || true
sgaf_merge_missing_keys_from_example .env .env.example
chmod 660 .env 2>/dev/null || true

if [[ "$MODE" != "quick" && "$SKIP_PRUNE" != true ]]; then
  AVAIL_KB="$(df -Pk "$ROOT" | awk 'NR==2 {print $4}')"
  if [[ -n "$AVAIL_KB" && "$AVAIL_KB" -lt 3670016 ]]; then
    echo ">>> Espacio libre bajo (<3.5 GB) — liberando caché Docker previo..."
    docker builder prune -af >/dev/null 2>&1 || true
    docker image prune -f >/dev/null 2>&1 || true
  fi
fi

echo ">>> Docker compose (${MODE})..."
case "$MODE" in
  full)
    docker compose up -d --build
    ;;
  frontend)
    docker compose up -d --build frontend
    docker compose restart backend
    ;;
  quick)
    docker compose up -d
    docker compose restart backend frontend
    ;;
esac

if [[ "$MODE" != "quick" && "$SKIP_PRUNE" != true ]]; then
  echo ">>> Limpiando imágenes huérfanas y caché de compilación..."
  docker image prune -f >/dev/null 2>&1 || true
  docker builder prune -af >/dev/null 2>&1 || true
fi

echo ">>> Esperando backend..."
BACKEND_READY=false
for _ in $(seq 1 30); do
  if docker exec sgaf_backend_prod python manage.py check 2>/dev/null; then
    BACKEND_READY=true
    break
  fi
  sleep 2
done
if [[ "$BACKEND_READY" != true ]]; then
  echo "ERROR: sgaf_backend_prod no respondió a manage.py check tras 60s." >&2
  exit 1
fi

echo ">>> Migraciones..."
docker exec sgaf_backend_prod python manage.py migrate --noinput

echo ">>> Archivos estáticos..."
docker exec sgaf_backend_prod python manage.py collectstatic --noinput

echo ">>> Verificando y recargando Nginx de Docker..."
docker exec sgaf_frontend_prod nginx -t
docker exec sgaf_frontend_prod nginx -s reload

echo ">>> Verificación post-despliegue..."
BUNDLE_FILE="$(docker exec sgaf_frontend_prod sh -c 'ls /usr/share/nginx/html/assets/index-*.js 2>/dev/null | head -n 1' || true)"
HEALTH_STATUS="$(docker exec sgaf_backend_prod python -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8000/api/health/?db=1', timeout=5); print(r.status)" 2>/dev/null || echo 'ERROR')"
NGINX_GZIP="$(docker exec sgaf_frontend_prod sh -c 'nginx -T 2>/dev/null | grep -m1 "gzip on;"' || echo 'no detectado')"

if [[ "$HEALTH_STATUS" != "200" ]]; then
  echo "ERROR: Healthcheck de backend falló (estado=${HEALTH_STATUS})." >&2
  exit 1
fi

PUBLIC_URL="$(sgaf_env_get .env SGAF_PUBLIC_URL)"
DISK_AVAIL="$(df -h "$ROOT" | awk 'NR==2 {print $4 " libres de " $2 " (" $5 " usado)"}')"
echo ""
echo "=== Despliegue cloud completado ==="
echo "  Bundle:     ${BUNDLE_FILE:-desconocido}"
echo "  API Health: ${HEALTH_STATUS}"
echo "  Nginx gzip: ${NGINX_GZIP}"
echo "  Disco:      ${DISK_AVAIL}"
echo "  URL:        ${PUBLIC_URL:-https://sgaf.slepiquique.gob.cl}/login"
echo "  Logs:       docker compose logs -f backend"
