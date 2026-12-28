#!/usr/bin/env bash
set -euo pipefail

SECRET_SOURCE="/etc/secrets/secrets.toml"
SECRET_TARGET=".streamlit/secrets.toml"

if [[ ! -r "$SECRET_SOURCE" ]]; then
  echo "Required Render secret file /etc/secrets/secrets.toml is missing or unreadable." >&2
  exit 1
fi

mkdir -p .streamlit
install -m 600 "$SECRET_SOURCE" "$SECRET_TARGET"

exec python -m streamlit run app.py \
  --server.address 0.0.0.0 \
  --server.port "${PORT:-10000}"
