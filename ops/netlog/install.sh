#!/usr/bin/env bash
# Passive Monitor: record every connection into and out of the server.
#
#   sudo ops/netlog/install.sh                     install, or update after a git pull
#   sudo ops/netlog/install.sh --webhook-from-app  alerts go to the dashboard's webhook
#   sudo ops/netlog/install.sh --webhook URL       alerts go to this webhook instead
#   sudo ops/netlog/install.sh --no-webhook        no alerts (the daily report is still saved)
#   sudo ops/netlog/install.sh --uninstall         remove it (the logs are kept)
#
# Then:  sudo netlog            the last 24 hours
#        sudo netlog --help     everything else
#
# Ubuntu / Debian with systemd. See DEPLOY.md, "Network logging".
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
LIB=/usr/local/lib/netlog
BIN=/usr/local/bin/netlog
ETC=/etc/netlog
LOGDIR=/var/log/netlog
SERVICES=(netlog-conntrack.service netlog-dns.service)
UNITS=("${SERVICES[@]}" netlog-report.service netlog-report.timer)

die() { echo "netlog: $*" >&2; exit 1; }

mode=install
webhook_action=""
webhook_url=""
while [ $# -gt 0 ]; do
  case "$1" in
    --uninstall) mode=uninstall ;;
    --webhook)
      [ $# -ge 2 ] || die "--webhook needs a URL"
      webhook_action=url; webhook_url="$2"; shift ;;
    --webhook-from-app) webhook_action=app ;;
    --no-webhook) webhook_action=none ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
  shift
done

[ "$(id -u)" -eq 0 ] || die "run it with sudo"
command -v systemctl >/dev/null || die "needs systemd"

if [ "$mode" = uninstall ]; then
  systemctl disable --now "${UNITS[@]}" 2>/dev/null || true
  for unit in "${UNITS[@]}"; do rm -f "/etc/systemd/system/$unit"; done
  systemctl daemon-reload
  rm -f /etc/logrotate.d/netlog "$BIN"
  rm -rf "$LIB"
  echo "netlog: removed. Kept: the logs in $LOGDIR and the settings in $ETC."
  exit 0
fi

# Set KEY=VALUE in netlog.conf, keeping its place (and comment) in the file.
set_conf() {
  local tmp
  tmp="$(mktemp)"
  K="$1" V="$2" awk '
    BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"]; done = 0 }
    index($0, k "=") == 1 { print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$ETC/netlog.conf" > "$tmp"
  install -m 0600 "$tmp" "$ETC/netlog.conf"
  rm -f "$tmp"
}

case "$webhook_action" in
  url)
    case "$webhook_url" in
      https://*) ;;
      *) die "the webhook URL must start with https://" ;;
    esac ;;
  app)
    [ -f "$REPO/data/config.json" ] || die "no $REPO/data/config.json: is this the live checkout?"
    python3 -I - "$REPO/data/config.json" <<'PY' || die "the dashboard has no webhook set (Settings -> Notifications)"
import json, sys
url = (json.load(open(sys.argv[1])).get("notify") or {}).get("webhook_url") or ""
sys.exit(0 if url.strip() else 1)
PY
    ;;
esac

# ---- packages
missing=()
for cmd in conntrack tcpdump python3; do
  command -v "$cmd" >/dev/null || missing+=("$cmd")
done
if [ ${#missing[@]} -gt 0 ]; then
  command -v apt-get >/dev/null || die "install these first: ${missing[*]}"
  echo "netlog: installing ${missing[*]}"
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}" >/dev/null
fi

# ---- the report, copied out of the checkout: it runs as root, so it must not
# live where a non-root user could change it.
install -d -m 0755 "$LIB"
install -m 0755 "$HERE/netlog_report.py" "$LIB/netlog_report.py"
install -m 0644 "$HERE/expected.conf" "$LIB/expected.conf"
cat > "$BIN" <<EOF
#!/bin/sh
exec python3 -I $LIB/netlog_report.py "\$@"
EOF
chmod 0755 "$BIN"

# ---- logs: root + the adm group (Ubuntu's log readers); setgid so new files
# inherit the group.
group=root
getent group adm >/dev/null && group=adm
install -d -m 2750 -o root -g "$group" "$LOGDIR" "$LOGDIR/reports"

# ---- settings, never overwritten once they exist
install -d -m 0755 "$ETC"
if [ ! -f "$ETC/netlog.conf" ]; then
  cat > "$ETC/netlog.conf" <<EOF
# netlog settings (ops/netlog/install.sh writes this once; edit freely).

# Times in the report.
NETLOG_TZ=Australia/Melbourne

# Alerts when something needs a look. Either a Slack / Teams / Discord
# incoming-webhook URL (install.sh --webhook URL), or 1 below to use the
# dashboard's own webhook from its Settings page (install.sh --webhook-from-app).
NETLOG_WEBHOOK=
NETLOG_USE_APP_WEBHOOK=0
# 1 = post every morning, even when nothing needs a look.
NETLOG_NOTIFY_ALWAYS=0

# The dashboard's config.json: its webhook and email server count as expected.
# Only those two settings are read from it.
NETLOG_APP_CONFIG=$REPO/data/config.json

# Megabytes sent to ONE destination in a day that are flagged even when the
# destination is expected.
NETLOG_SENT_ALERT_MB=100

# Addresses of this server that \`hostname -I\` does not show (space-separated).
NETLOG_LOCAL_IPS=
EOF
  chmod 0600 "$ETC/netlog.conf"
fi
if [ ! -f "$ETC/expected.local.conf" ]; then
  cat > "$ETC/expected.local.conf" <<'EOF'
# Your additions to the netlog expected list. Never overwritten by install.sh.
# Same format as /usr/local/lib/netlog/expected.conf, one per line:
#   a name (matches it and everything under it), an address or network, or
#   "port N" for an inbound port that is meant to answer. Anything after the
#   first word is a note.
#
# backup.example.net      off-site backups
# 198.51.100.0/24         office network
EOF
fi
case "$webhook_action" in
  url)  set_conf NETLOG_WEBHOOK "$webhook_url"; set_conf NETLOG_USE_APP_WEBHOOK 0 ;;
  app)  set_conf NETLOG_WEBHOOK ""; set_conf NETLOG_USE_APP_WEBHOOK 1 ;;
  none) set_conf NETLOG_WEBHOOK ""; set_conf NETLOG_USE_APP_WEBHOOK 0 ;;
esac

# ---- services
install -m 0644 "$HERE/netlog.logrotate" /etc/logrotate.d/netlog
for unit in "${UNITS[@]}"; do
  install -m 0644 "$HERE/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --quiet "${SERVICES[@]}" netlog-report.timer
systemctl restart "${SERVICES[@]}"
systemctl start netlog-report.timer

sleep 2
failed=0
for svc in "${SERVICES[@]}"; do
  if ! systemctl is-active --quiet "$svc"; then
    echo "netlog: $svc did not start:" >&2
    journalctl -u "$svc" -n 15 --no-pager >&2 || true
    failed=1
  fi
done
[ "$failed" -eq 0 ] || exit 1

echo "netlog: recording to $LOGDIR"
echo "  report now:       sudo netlog --hours 1"
echo "  daily report:     07:05 Melbourne time, saved in $LOGDIR/reports/"
# (Read with grep, never sourced: a webhook URL can hold '&'.)
if grep -Eq '^NETLOG_WEBHOOK=.|^NETLOG_USE_APP_WEBHOOK=1' "$ETC/netlog.conf"; then
  echo "  alerts:           on (when something needs a look)"
else
  echo "  alerts:           off. To get them in the dashboard's channel:"
  echo "                    sudo $HERE/install.sh --webhook-from-app"
fi
echo "  your additions:   $ETC/expected.local.conf"
