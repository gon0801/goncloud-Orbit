#!/usr/bin/env bash
set -euo pipefail
: "${WORK_THEME_ID:?WORK_THEME_ID vacío}"
: "${SHOPIFY_CLI_THEME_TOKEN:?token vacío}"
STORE="${STORE:-0uv3ny-cr.myshopify.com}"
test -f layout/theme.liquid
python3 - "$WORK_THEME_ID" "$STORE" <<'PY'
import json, subprocess, sys, os
theme_id = int(sys.argv[1])
raw = subprocess.check_output(["shopify","theme","list",f"--store={sys.argv[2]}","--password="+os.environ["SHOPIFY_CLI_THEME_TOKEN"],"--json"], text=True)
data = json.loads(raw)
themes = data if isinstance(data, list) else data.get("themes", [])
theme = next((t for t in themes if int(t["id"]) == theme_id), None)
if theme is None or theme.get("role") != "unpublished":
    raise SystemExit("Destino ausente o no unpublished; push abortado")
PY
if [[ "${1:-}" == "--dev" ]]; then
  exec shopify theme dev --store="$STORE" --password="$SHOPIFY_CLI_THEME_TOKEN" --theme "$WORK_THEME_ID" --path . --nodelete --live-reload hot-reload --port 9292
fi
shopify theme push --store="$STORE" --password="$SHOPIFY_CLI_THEME_TOKEN" --theme "$WORK_THEME_ID" --path . --nodelete --json
