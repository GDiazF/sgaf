#!/usr/bin/env bash
# Despliegue / actualización automatizada en servidor Ubuntu.
# Uso:
#   ./scripts/deploy.sh              # build + migrate + collectstatic
#   ./scripts/deploy.sh --quick      # sin rebuild de imágenes
#   ./scripts/deploy.sh --backup     # respaldo DB antes de desplegar
#   ./scripts/deploy.sh --extra-hosts svtest,dominio.local
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck source=lib/env_file.sh
source "$ROOT/scripts/lib/env_file.sh"

QUICK=false
BACKUP=false
EXTRA_HOSTS=""
SYNC_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --quick)
      QUICK=true
      shift
      ;;
    --backup)
      BACKUP=true
      shift
      ;;
    --extra-hosts)
      EXTRA_HOSTS="$2"
      SYNC_ARGS+=(--extra-hosts "$2")
      shift 2
      ;;
    -h|--help)
      echo "Uso: $0 [--quick] [--backup] [--extra-hosts host1,host2]"
      exit 0
      ;;
    *)
      echo "Opción desconocida: $1" >&2
      exit 1
      ;;
  esac
done

echo "=== SGAF deploy ==="
if command -v git >/dev/null 2>&1 && [[ -d .git ]]; then
  GIT_BRANCH="$(git branch --show-current 2>/dev/null || echo 'detached')"
  GIT_COMMIT="$(git log -n 1 --oneline 2>/dev/null || echo 'desconocido')"
  echo "  Rama:   ${GIT_BRANCH}"
  echo "  Commit: ${GIT_COMMIT}"
fi

if [[ "$BACKUP" == true ]]; then
  echo ">>> Respaldo de base de datos..."
  mkdir -p "$HOME/sgaf_backups"
  STAMP="$(date +%Y%m%d_%H%M%S)"
  if docker ps --format '{{.Names}}' | grep -q '^sgaf_db_prod$'; then
    DB_USER_VAL="$(sgaf_env_get .env DB_USER)"
    DB_NAME_VAL="$(sgaf_env_get .env DB_NAME)"
    DB_USER_VAL="${DB_USER_VAL:-sgaf_user}"
    DB_NAME_VAL="${DB_NAME_VAL:-sgaf_db}"
    docker exec sgaf_db_prod pg_dump -U "$DB_USER_VAL" "$DB_NAME_VAL" | gzip -9 \
      > "$HOME/sgaf_backups/respaldo_${STAMP}.sql.gz"
    echo "    Guardado: $HOME/sgaf_backups/respaldo_${STAMP}.sql.gz"
    # Retener los últimos 7 respaldos para evitar llenar el disco
    ls -1t "$HOME/sgaf_backups"/respaldo_*.sql* 2>/dev/null | tail -n +8 | xargs -r rm -f
  else
    echo "    Contenedor sgaf_db_prod no está corriendo — omitiendo respaldo." >&2
  fi
fi

echo ">>> Configuración .env..."
chmod +x scripts/*.sh scripts/lib/*.sh 2>/dev/null || true
./scripts/setup_env.sh
sgaf_merge_missing_keys_from_example .env .env.example
if [[ -n "$EXTRA_HOSTS" ]]; then
  ./scripts/sync_env_network.sh --extra-hosts "$EXTRA_HOSTS"
else
  ./scripts/sync_env_network.sh
fi

echo ">>> Docker compose..."
if [[ "$QUICK" == true ]]; then
  docker compose up -d
else
  docker compose up -d --build
  docker image prune -f >/dev/null 2>&1 || true
fi

echo ">>> Esperando backend..."
BACKEND_READY=false
for i in $(seq 1 30); do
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

echo ">>> Verificando y recargando Nginx..."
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
echo ""
echo "=== Despliegue completado ==="
echo "  Bundle:     ${BUNDLE_FILE:-desconocido}"
echo "  API Health: ${HEALTH_STATUS}"
echo "  Nginx gzip: ${NGINX_GZIP}"
echo "  URL:        ${PUBLIC_URL:-http://localhost}/login"
echo "  Logs: docker compose logs -f backend"
echo ""
echo "Si el login falla con 400, ejecute: ./scripts/sync_env_network.sh y docker compose up -d backend"
