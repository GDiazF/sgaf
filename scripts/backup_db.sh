#!/usr/bin/env bash
# --------------------------------------------------------
# SGAF PORTABLE - BACKUP ENGINE (unificado con .env)
# --------------------------------------------------------
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck source=lib/env_file.sh
source "$ROOT/scripts/lib/env_file.sh"

DB_CONTAINER="sgaf_db_prod"
DB_USER="${DB_USER:-$(sgaf_env_get .env DB_USER)}"
DB_NAME="${DB_NAME:-$(sgaf_env_get .env DB_NAME)}"
DB_USER="${DB_USER:-sgaf_user}"
DB_NAME="${DB_NAME:-sgaf_db}"

BACKUP_DIR="./respaldos"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
FILENAME="backup_${DB_NAME}_${TIMESTAMP}.sql.gz"

mkdir -p "$BACKUP_DIR"

echo "Iniciando volcado de base de datos [$DB_NAME]..."
docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" "$DB_NAME" | gzip -9 > "${BACKUP_DIR}/${FILENAME}"

echo "Respaldo listo: ${BACKUP_DIR}/${FILENAME}"
find "$BACKUP_DIR" -name "*.gz" -type f -mtime +30 -delete
echo "Rotación completada (se eliminaron archivos > 30 días)."
