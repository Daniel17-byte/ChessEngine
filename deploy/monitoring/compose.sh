#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
password=deploy/monitoring/.grafana-password
if [ ! -e "$password" ]; then
    (umask 077; set -C; openssl rand -hex 24 > "$password")
fi
if [ ! -s "$password" ]; then
    echo "Missing Grafana password in $password" >&2
    exit 1
fi
if [ "${1:-}" = "--scale" ]; then
    shift
    exec docker compose -f docker-compose.yaml -f docker-compose.monitoring.yaml -f docker-compose.scale.yaml "$@"
fi
exec docker compose -f docker-compose.yaml -f docker-compose.monitoring.yaml "$@"
