#!/usr/bin/env bash
# Configure a fresh local installation with a public ZITADEL client.
set -euo pipefail

if [[ ! -f compose.yaml ]]; then
  echo "Run this from the AI Gateway repository root." >&2
  exit 1
fi
if [[ -e .env || -L .env ]]; then
  echo ".env already exists. Keep the existing secrets and edit sign-in settings there." >&2
  exit 1
fi

read -rp 'ZITADEL issuer URL: ' issuer
read -rp 'ZITADEL client ID: ' client
if [[ ! $issuer =~ ^https://[[:alnum:]][[:alnum:].-]*(:[0-9]+)?/?$ || ! $client =~ ^[[:alnum:]_.@-]+$ ]]; then
  echo "Enter the ZITADEL HTTPS issuer URL and public client ID." >&2
  exit 1
fi

password=$(openssl rand -hex 32)
key=$(openssl rand -base64 32 | tr '+/' '-_')
umask 077
set -C
cat > .env <<EOF
DOCS_GATEWAY_URL=http://localhost:4501
AUTH_PROVIDER=zitadel
OIDC_ISSUER=${issuer%/}
OIDC_CLIENT_ID=$client
DB_PASSWORD=$password
CREDENTIAL_ENCRYPTION_KEY=$key
EOF
echo "Created .env. Back it up securely to preserve access to saved provider keys."
