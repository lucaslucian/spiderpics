#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$EUID" -ne 0 ]; then echo "Execute como root ou com sudo."; exit 1; fi
command -v python3 >/dev/null
command -v systemctl >/dev/null
command -v runuser >/dev/null

# Test before updating the service. No live searches.
python3 -B test_core.py
if ! id spiderpics >/dev/null 2>&1; then
    useradd --system --home-dir /var/lib/spiderpics --shell /usr/sbin/nologin spiderpics
fi
install -d -m 0750 -o spiderpics -g spiderpics /var/lib/spiderpics
install -d -m 0755 /opt/spiderpics-app/static
for f in app.py core.py; do
    if ! cmp -s "$f" "/opt/spiderpics-app/$f"; then install -m 0644 "$f" "/opt/spiderpics-app/$f"; fi
done
for f in index.html style.css app.js; do
    if ! cmp -s "static/$f" "/opt/spiderpics-app/static/$f"; then install -m 0644 "static/$f" "/opt/spiderpics-app/static/$f"; fi
done

if [ ! -f /etc/spiderpics.env ]; then
    bind=127.0.0.1
    if command -v tailscale >/dev/null 2>&1; then
        tip=$(tailscale ip -4 2>/dev/null | head -n1 || true)
        if [[ "$tip" =~ ^100\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then bind="$tip"; fi
    fi
    port=3006
    if [ -t 0 ]; then
        read -r -p "IP de escuta [$bind]: " entered
        bind=${entered:-$bind}
        read -r -p "Porta [$port]: " entered
        port=${entered:-$port}
    fi
    python3 - "$bind" "$port" <<'PY'
import ipaddress,sys
ip=ipaddress.IPv4Address(sys.argv[1]); port=int(sys.argv[2])
if ip != ipaddress.IPv4Address('127.0.0.1') and ip not in ipaddress.IPv4Network('100.64.0.0/10'):
    raise SystemExit("Use localhost ou IP do Tailscale.")
if not 1024 <= port <= 65535:
    raise SystemExit("Porta inválida.")
PY
    printf 'SPIDERPICS_BIND=%s\nSPIDERPICS_PORT=%s\nSPIDERPICS_STATE=/var/lib/spiderpics\n' "$bind" "$port" > /etc/spiderpics.env
    chmod 0644 /etc/spiderpics.env
fi

if [ ! -f /var/lib/spiderpics/auth.json ]; then
    runuser -u spiderpics -- env SPIDERPICS_STATE=/var/lib/spiderpics python3 /opt/spiderpics-app/app.py init-auth
fi
cat > /etc/systemd/system/spiderpics.service <<'UNIT'
[Unit]
Description=SpiderPics manual media discovery
After=network-online.target tailscaled.service searxng-guard.service
Wants=network-online.target

[Service]
Type=simple
User=spiderpics
Group=spiderpics
EnvironmentFile=/etc/spiderpics.env
ExecStart=/usr/bin/python3 /opt/spiderpics-app/app.py
Restart=on-failure
RestartSec=8
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/var/lib/spiderpics
RestrictAddressFamilies=AF_INET AF_UNIX

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable spiderpics
systemctl restart spiderpics
bind=$(sed -n 's/^SPIDERPICS_BIND=//p' /etc/spiderpics.env)
port=$(sed -n 's/^SPIDERPICS_PORT=//p' /etc/spiderpics.env)
for i in $(seq 1 15); do
    if python3 - "$bind" "$port" <<'PY' 2>/dev/null
import urllib.request,sys,json
with urllib.request.urlopen('http://'+sys.argv[1]+':'+sys.argv[2]+'/healthz',timeout=2) as r:
    if not json.load(r).get('manual_only'): raise SystemExit(1)
PY
    then
        echo "SpiderPics: http://$bind:$port"
        echo "Operação manual. Nenhuma busca foi iniciada."
        exit 0
    fi
    sleep 1
done
echo "Falha ao verificar SpiderPics. Consulte os logs:"
journalctl -u spiderpics -n 25 --no-pager
exit 1
