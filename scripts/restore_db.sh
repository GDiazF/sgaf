#!/usr/bin/env bash
# --------------------------------------------------------
# SGAF PORTABLE - RESTORE ENGINE (unificado con .env)
# --------------------------------------------------------
set -euo pipefail

if [[ -z "${1:-}" ]]; then
    echo "USO: bash scripts/restore_db.sh ruta/al/archivo/backup.sql[.gz]"
    exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# shellcheck source=lib/env_file.sh
source "$ROOT/scripts/lib/env_file.sh"

FILE="$1"
DB_CONTAINER="sgaf_db_prod"
DB_USER="${DB_USER:-$(sgaf_env_get .env DB_USER)}"
DB_NAME="${DB_NAME:-$(sgaf_env_get .env DB_NAME)}"
DB_USER="${DB_USER:-sgaf_user}"
DB_NAME="${DB_NAME:-sgaf_db}"

echo "PRECAUCIÓN: Esto sobrescribirá la base de datos [${DB_NAME}] con ${FILE}."
read -r -p "¿Estás seguro de continuar? (s/n): " confirm
if [[ "$confirm" != [sS] ]]; then
    exit 1
fi

echo "Restaurando base de datos [${DB_NAME}]..."
if [[ "$FILE" == *.gz ]]; then
    zcat "$FILE" | docker exec -i "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME"
else
    cat "$FILE" | docker exec -i "$DB_CONTAINER" psql -U "$DB_USER" -d "$DB_NAME"
fi

echo "Restauración completada con éxito."
