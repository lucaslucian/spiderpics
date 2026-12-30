#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$EUID" -ne 0 ]; then echo "Execute como root ou sudo."; exit 1; fi
command -v docker >/dev/null
command -v curl >/dev/null
docker compose version >/dev/null
id spiderpics >/dev/null
target=/opt/spiderpics-app/viewer
install -d -m 0750 "$target"
install -d -m 0700 -o spiderpics -g spiderpics /var/lib/spiderpics-viewer
for f in Dockerfile compose.yml worker.py egress.py test_viewer.py; do
    install -m 0644 "viewer/$f" "$target/$f"
done
if [ ! -f "$target/.env" ]; then
    umask 077
    {
        printf "VIEWER_UID=%s\n" "$(id -u spiderpics)"
        printf "VIEWER_GID=%s\n" "$(id -g spiderpics)"
        printf "VIEWER_PROXY_TOKEN=%s\n" "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
    } > "$target/.env"
    umask 022
fi
# Official Playwright sandbox profile; never launch with sandbox disabled.
if [ ! -f "$target/seccomp_profile.json" ]; then
    tmp=$(mktemp)
    trap 'rm -f "$tmp"' EXIT
    curl -fsSL --max-time 45 https://raw.githubusercontent.com/microsoft/playwright/v1.66.0/utils/docker/seccomp_profile.json -o "$tmp"
    python3 - "$tmp" <<'PY2'
import json, sys
with open(sys.argv[1]) as f: p=json.load(f)
if p.get("defaultAction")!="SCMP_ACT_ERRNO" or not isinstance(p.get("syscalls"),list) or len(p["syscalls"])<10:
    raise SystemExit("Perfil seccomp inválido; instalação interrompida.")
PY2
    install -m 0644 "$tmp" "$target/seccomp_profile.json"
fi
cd "$target"
docker compose -p spiderpics-viewer up -d --build
for _ in $(seq 1 30); do
    if runuser -u spiderpics -- curl -fsS --max-time 2 --unix-socket /var/lib/spiderpics-viewer/viewer.sock http://localhost/health >/dev/null 2>&1; then
        echo "Visualizador disponível. O Chromium só será iniciado ao abrir uma página manualmente."
        exit 0
    fi
    sleep 2
done
echo "Visualizador indisponível. Consulte: docker compose -p spiderpics-viewer logs --tail 30"
exit 1
