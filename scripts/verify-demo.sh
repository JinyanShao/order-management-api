#!/usr/bin/env bash
# Reproduce the public health check and business-flow acceptance checks.
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
result="$($root_dir/scripts/demo.sh)"

jq -e '
  .order_status == "confirmed" and
  .order_total_cents == 5000 and
  .remaining_stock == 10
' <<<"$result" >/dev/null

echo "Demo verification passed"
echo "$result" | jq .
