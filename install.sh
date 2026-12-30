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

CONFIG=/etc/spiderpics.env
bind=127.0.0.1
port=3006
if [ -f "$CONFIG" ]; then
    bind=$(sed -n 's/^SPIDERPICS_BIND=//p' "$CONFIG" | head -n1)
    port=$(sed -n 's/^SPIDERPICS_PORT=//p' "$CONFIG" | head -n1)
    bind=${bind:-127.0.0.1}
    port=${port:-3006}
fi
bind=${SPIDERPICS_BIND:-$bind}
port=${SPIDERPICS_PORT:-$port}
if [ ! -f "$CONFIG" ] && [ -t 0 ]; then
    if [ -z "${SPIDERPICS_BIND:-}" ]; then
        read -r -p "IPs de escuta, separados por vírgula [$bind]: " entered
        bind=${entered:-$bind}
    fi
    if [ -z "${SPIDERPICS_PORT:-}" ]; then
        read -r -p "Porta [$port]: " entered
        port=${entered:-$port}
    fi
fi
python3 - "$CONFIG" "$bind" "$port" <<'PY'
import sys, pathlib, shutil, datetime
from app import parse_bind_addresses
path=pathlib.Path(sys.argv[1])
addresses=",".join(parse_bind_addresses(sys.argv[2].strip('"')))
port=int(sys.argv[3].strip('"'))
if not 1024<=port<=65535: raise SystemExit("Porta inválida.")
old=path.read_text() if path.exists() else ""
values={"SPIDERPICS_BIND":addresses,"SPIDERPICS_PORT":str(port)}
if not old: values["SPIDERPICS_STATE"]="/var/lib/spiderpics"
lines=[]
for line in old.splitlines():
    key=line.split("=",1)[0]
    if key in values: continue
    lines.append(line)
lines += [f"{k}={v}" for k,v in values.items()]
new="\n".join(lines)+"\n"
if new!=old:
    if path.exists():
        backup=path.with_name(path.name+".bak-"+datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(path,backup)
        print("Backup:",backup)
    path.write_text(new)
    path.chmod(0o644)
PY

if [ ! -f /var/lib/spiderpics/auth.json ]; then
    runuser -u spiderpics -- env SPIDERPICS_STATE=/var/lib/spiderpics python3 /opt/spiderpics-app/app.py init-auth
fi
cat > /etc/systemd/system/spiderpics.service <<'UNIT'
[Unit]
Description=SpiderPics manual media discovery
After=network-online.target searxng-guard.service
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
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
for address in sys.argv[1].split(','):
    with opener.open('http://'+address+':'+sys.argv[2]+'/healthz',timeout=2) as r:
        if not json.load(r).get('manual_only'): raise SystemExit(1)
PY
    then
        printf "SpiderPics disponível em:\n"
        IFS=, read -ra addresses <<< "$bind"
        for address in "${addresses[@]}"; do echo "http://$address:$port"; done
        echo "Operação manual. Nenhuma busca foi iniciada."
        if [ -f /opt/spiderpics-app/viewer/.env ]; then bash install-viewer.sh; fi
        exit 0
    fi
    sleep 1
done
echo "Falha ao verificar SpiderPics. Consulte os logs:"
journalctl -u spiderpics -n 25 --no-pager
exit 1
