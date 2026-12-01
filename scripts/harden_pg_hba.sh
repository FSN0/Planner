#!/bin/bash
# Restringe quién puede entrar a Postgres desde fuera de Docker.
#
# El puerto del agente (AGENT_READONLY_DB_PORT, 54329) se publica en 0.0.0.0 y
# Docker se salta UFW. Sin esto, el superusuario `postgres` era accesible desde
# Internet con solo la contraseña (detectado nov-2026). Aquí:
#   - red interna de Docker (172.16.0.0/12): todos los usuarios (app, celery)
#   - desde fuera: solo agent_readonly; el resto, rechazado
# Idempotente. Lo llama scripts/ensure_agent_readonly.sh en cada despliegue.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"

docker compose -f "$COMPOSE_FILE" exec -T db sh -c '
set -e
f="$PGDATA/pg_hba.conf"
if grep -q "^host all all 0.0.0.0/0 reject$" "$f"; then
  echo "pg_hba ya restringido"
  exit 0
fi
cp "$f" "$f.bak-$(date +%Y%m%d%H%M%S)"
# Quitar la regla abierta que añade la imagen oficial y poner las nuestras.
sed -i "/^host all all all \(md5\|scram-sha-256\)$/d" "$f"
cat >> "$f" <<HBA
# Red interna de Docker (app, celery, host vía gateway)
host all all 172.16.0.0/12 md5
# Desde fuera: solo el usuario de solo lectura del agente
host all agent_readonly 0.0.0.0/0 md5
host all agent_readonly ::/0 md5
host all all 0.0.0.0/0 reject
host all all ::/0 reject
HBA
echo "pg_hba restringido"
'
docker compose -f "$COMPOSE_FILE" exec -T db psql -U postgres -Atc "SELECT pg_reload_conf()" >/dev/null
