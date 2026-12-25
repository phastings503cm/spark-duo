#!/usr/bin/env bash
# Install / update Spark Duo (the dual DGX Spark portal) on the head Spark.   sudo bash deploy/duo/install.sh
#
# Copies the app to /opt/spark-duo, keeps/writes /etc/spark-duo/duo.json (the pair's
# addresses), generates a self-signed cert for :8998, and runs the systemd service.
# An existing /etc/spark-duo/duo.json is preserved; pass DUO_CONF_SRC=/path/to/duo.json
# on the first install to seed it from a prepared file.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo:  sudo bash $0" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
PORTAL_ONLY=0
if [[ -d "$HERE/swapper/duo" ]]; then
  SRC="$HERE"                                    # the full source release: deploy/duo/install.sh
elif [[ -d "$HERE/../../swapper/duo" ]]; then
  SRC="$(cd "$HERE/../.." && pwd)"               # a source checkout: <repo>/deploy/duo/install.sh
elif [[ -f "$HERE/pair.py" && -f "$HERE/app.py" && -f "$HERE/catalog.json" ]]; then
  SRC="$HERE"; PORTAL_ONLY=1                     # spark-duo-<version>-portal.tar.gz: the portal on its own
else
  echo "Can't tell where Spark Duo's files are (run deploy/duo/install.sh from a release or checkout)." >&2
  exit 1
fi
APP=/opt/spark-duo
CONF=/etc/spark-duo
STATE=/var/lib/spark-duo
PORT=8998

python3 - <<'PY' || { echo "Spark Duo needs Python 3.10 or newer." >&2; exit 1; }
import sys
sys.exit(0 if sys.version_info >= (3, 10) else 1)
PY

if [[ "$PORTAL_ONLY" == 1 ]]; then VER_FILE="$SRC/VERSION"; else VER_FILE="$SRC/swapper/VERSION"; fi
echo "==> installing Spark Duo $(tr -d '[:space:]' < "$VER_FILE" 2>/dev/null || echo '?') to $APP"
install -d -m 0755 "$APP" "$APP/web"
install -d -m 0700 "$CONF" "$STATE"
if [[ "$PORTAL_ONLY" == 1 ]]; then
  install -m 0644 "$SRC"/*.py "$SRC"/catalog.json "$VER_FILE" "$APP/"
  install -m 0644 "$SRC"/web/* "$APP/web/"
  SERVICE_SRC="$SRC/spark-duo.service"
else
  # the Swapper's modules the pair engine reuses (config.py: placeholder rendering; engine.py: Job, sh, http_json)
  install -m 0644 "$SRC"/swapper/*.py "$VER_FILE" "$APP/"
  install -m 0644 "$SRC"/swapper/duo/*.py "$SRC"/swapper/duo/catalog.json "$APP/"
  install -m 0644 "$SRC"/swapper/duo/web/* "$APP/web/"
  SERVICE_SRC="$SRC/deploy/duo/spark-duo.service"
fi

# the pair engine imports `config` and `engine` from the app dir: point ROOT there via env
if [[ ! -s "$CONF/duo.json" ]]; then
  if [[ -n "${DUO_CONF_SRC:-}" && -s "$DUO_CONF_SRC" ]]; then
    install -m 0640 "$DUO_CONF_SRC" "$CONF/duo.json"
    echo "==> seeded $CONF/duo.json from $DUO_CONF_SRC"
  elif [[ "$PORTAL_ONLY" == 1 || ! -s "$SRC/deploy/duo/duo.json" ]]; then
    echo "No $CONF/duo.json yet: pass DUO_CONF_SRC=/path/to/duo.json (or install from the full source release)." >&2
    exit 1
  else
    install -m 0640 "$SRC/deploy/duo/duo.json" "$CONF/duo.json"
    echo "==> wrote $CONF/duo.json (edit the pair's addresses there and restart: systemctl restart spark-duo)"
  fi
else
  echo "==> keeping existing $CONF/duo.json"
fi

if [[ ! -s "$CONF/tls.crt" ]]; then
  echo "==> generating a self-signed certificate (10 years)"
  SAN="DNS:localhost,DNS:$(hostname),IP:127.0.0.1"
  for ip in $(hostname -I); do [[ "$ip" == *:* ]] || SAN+=",IP:$ip"; done
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -keyout "$CONF/tls.key" -out "$CONF/tls.crt" \
    -subj "/CN=Spark Duo ($(hostname))" -addext "subjectAltName=$SAN" 2>/dev/null
  chmod 600 "$CONF/tls.key"
fi

cat > /usr/local/sbin/spark-duo-reset-login <<'RESET'
#!/usr/bin/env bash
# Forget the Spark Duo web logins so the next visitor creates a new admin.
set -e
rm -f /etc/spark-duo/users.json /etc/spark-duo/secret.key
systemctl restart spark-duo
echo "Logins cleared. Visit https://<spark>:8998 to create the admin login."
RESET
chmod 755 /usr/local/sbin/spark-duo-reset-login

install -m 0644 "$SERVICE_SRC" /etc/systemd/system/spark-duo.service
systemctl daemon-reload
systemctl enable spark-duo >/dev/null 2>&1
systemctl restart spark-duo

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT/tcp" >/dev/null && echo "==> ufw: allowed $PORT/tcp"
fi

for _ in $(seq 1 60); do
  curl -ksf "https://127.0.0.1:$PORT/api/session" >/dev/null && break; sleep 0.5
done
if curl -ksf "https://127.0.0.1:$PORT/api/session" >/dev/null; then
  IP=$(hostname -I 2>/dev/null | awk '{print $1}')
  echo
  echo "  Spark Duo is up:  https://${IP:-<spark-ip>}:$PORT"
  echo "  (self-signed certificate: accept the browser warning once)"
  echo "  First visit: create the admin login.  Forgot it?  sudo spark-duo-reset-login"
else
  echo "Service did not answer; see: journalctl -u spark-duo -n 50" >&2
  exit 1
fi
