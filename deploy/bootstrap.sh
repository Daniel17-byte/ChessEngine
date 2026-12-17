#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
set -C
for file in .progress-key ai-engine/.admin-token; do
    if [ ! -e "$file" ]; then openssl rand -hex 32 > "$file"; fi
    test -s "$file" || { echo "Empty secret: $file" >&2; exit 1; }
done
if [ ! -e .env ]; then
    password=$(openssl rand -hex 24)
    cat > .env <<ENV
CHESS_MYSQL_VERSION=8.0.46
MYSQL_ROOT_PASSWORD=$password
SPRING_DATASOURCE_USERNAME=root
SPRING_DATASOURCE_PASSWORD=$password
RABBITMQ_DEFAULT_USER=chess
RABBITMQ_DEFAULT_PASS=$(openssl rand -hex 24)
CHESS_ENCODER_SECRET=$(openssl rand -hex 32)
CHESS_JWT_SECRET=$(openssl rand -base64 32)
CHESS_HTTP_PORT=3000
STRIPE_SECRET_KEY=
STRIPE_WEBHOOK_SECRET=
STRIPE_PRICE_ID=
STRIPE_PREMIUM_PRICE_ID=
PAYMENT_RETURN_URL=http://localhost:3000/premium
ENV
fi
docker compose config -q
