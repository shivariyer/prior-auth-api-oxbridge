#!/usr/bin/env bash
# Apply the schema to a throwaway Postgres 16 and run the constraint tests.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
name="prior-auth-schema-$$"

cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run -d --name "$name" \
  -e POSTGRES_HOST_AUTH_METHOD=trust \
  -e POSTGRES_DB=prior_auth \
  postgres:16-alpine >/dev/null

ready=0
for _ in $(seq 1 40); do
  if docker exec "$name" pg_isready -U postgres -d prior_auth >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" -ne 1 ]]; then
  echo "postgres did not become ready" >&2
  docker logs "$name" >&2 || true
  exit 1
fi

docker exec -i "$name" psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 \
  < "$root/db/migrations/001_schema.sql"
docker exec -i "$name" psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 \
  < "$root/db/tests/constraints.sql"
