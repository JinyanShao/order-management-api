#!/usr/bin/env bash
# Create a small, self-contained tenant and exercise the core order workflow.
# Requires: curl and jq. Start the stack with `docker compose up --build -d` first.
set -euo pipefail

api_url="${API_URL:-http://localhost:8000}"
run_id="${DEMO_RUN_ID:-$(date +%s)}"
slug="demo-${run_id}"
email="owner+${run_id}@demo.example.com"
password="${DEMO_PASSWORD:-Demo-Only-Password-2026!}"

require() { command -v "$1" >/dev/null || { echo "Missing required command: $1" >&2; exit 1; }; }
require curl
require jq
auth_header=()

request() {
  local method="$1" path="$2" body="${3:-}" response status
  if [[ -n "$body" ]]; then
    response="$(curl -sS -w $'\n%{http_code}' -X "$method" "$api_url$path" \
      -H 'Content-Type: application/json' "${auth_header[@]}" -d "$body")"
  else
    response="$(curl -sS -w $'\n%{http_code}' -X "$method" "$api_url$path" "${auth_header[@]}")"
  fi
  status="${response##*$'\n'}"
  body="${response%$'\n'*}"
  if [[ "$status" != 2* ]]; then
    echo "${method} ${path} failed (${status}): ${body}" >&2
    exit 1
  fi
  printf '%s' "$body"
}

for _ in {1..30}; do
  if health="$(curl -sS --fail "$api_url/health" 2>/dev/null)"; then
    break
  fi
  sleep 1
done
if [[ "${health:-}" != *'"status":"ok"'* ]]; then
  echo "API did not become healthy within 30 seconds: $api_url" >&2
  exit 1
fi
[[ "$(jq -r '.status' <<<"$health")" == "ok" ]]

tokens="$(request POST /api/v1/auth/register "$(jq -n \
  --arg slug "$slug" --arg email "$email" --arg password "$password" \
  '{organization_name:"Demo Operations", organization_slug:$slug, email:$email, password:$password}')")"
token="$(jq -er '.access_token' <<<"$tokens")"
auth_header=(-H "Authorization: Bearer $token")

customer="$(request POST /api/v1/customers '{"name":"Helvetia Retail AG","email":"buyer@helvetia.example","country":"CH"}')"
product="$(request POST /api/v1/products '{"sku":"DEMO-WIDGET","name":"Demo Widget","unit_price_cents":2500,"stock_quantity":12}')"
customer_id="$(jq -er '.id' <<<"$customer")"
product_id="$(jq -er '.id' <<<"$product")"

auth_header+=(-H "Idempotency-Key: demo-order-${run_id}")
order="$(request POST /api/v1/orders "$(jq -n --arg customer_id "$customer_id" --arg product_id "$product_id" \
  '{customer_id:$customer_id, currency:"CHF", items:[{product_id:$product_id, quantity:2}]}')")"
order_id="$(jq -er '.id' <<<"$order")"
order_version="$(jq -er '.version' <<<"$order")"
confirmed="$(request POST "/api/v1/orders/${order_id}/confirm" "$(jq -n --argjson version "$order_version" '{version:$version}')")"
remaining_stock="$(request GET "/api/v1/products/${product_id}")"

jq -n \
  --arg api_url "$api_url" --arg organization_slug "$slug" --arg order_id "$order_id" \
  --argjson confirmed "$confirmed" --argjson product "$remaining_stock" \
  '{api_url:$api_url, organization_slug:$organization_slug, order_id:$order_id,
    order_status:$confirmed.status, order_total_cents:$confirmed.total_amount_cents,
    remaining_stock:$product.stock_quantity}'
