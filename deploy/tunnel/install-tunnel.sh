#!/usr/bin/env bash
# One-time setup for on-demand Cloudflare Tunnel access on the KTVibes LXC.
#
# Run as root INSIDE the container:
#   bash /opt/ktvibes/app/deploy/tunnel/install-tunnel.sh
#
# Safe to re-run. Does NOT enable or start ktvibes-tunnel.service (start it only
# while hosting karaoke, since KTVibes has no authentication).
set -euo pipefail

APP_USER=ktvibes
SERVICE_FILE=ktvibes-tunnel.service
SUDOERS_FILE=/etc/sudoers.d/ktvibes-tunnel
here=$(cd "$(dirname "$0")" && pwd)

[[ $EUID -eq 0 ]] || { echo "Run as root inside the container." >&2; exit 1; }
[[ -f "$here/$SERVICE_FILE" ]] || { echo "Missing $here/$SERVICE_FILE" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "==> Installing cloudflared from Cloudflare's official APT repository"
  mkdir -p --mode=0755 /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg | tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
  echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
    > /etc/apt/sources.list.d/cloudflared.list
  apt-get update -o DPkg::Lock::Timeout=120
  apt-get install -y -o DPkg::Lock::Timeout=120 cloudflared
else
  echo "==> cloudflared is already installed: $(cloudflared --version)"
fi

echo "==> Installing /etc/systemd/system/$SERVICE_FILE (on-demand; not enabled on boot)"
install -m 0644 "$here/$SERVICE_FILE" "/etc/systemd/system/$SERVICE_FILE"
systemctl daemon-reload

echo "==> Installing passwordless sudo rule for $APP_USER to control $SERVICE_FILE"
tmp_sudoers=$(mktemp)
trap 'rm -f "$tmp_sudoers"' EXIT
cat > "$tmp_sudoers" <<EOF
$APP_USER ALL=(root) NOPASSWD: /usr/bin/systemctl start ktvibes-tunnel, /usr/bin/systemctl stop ktvibes-tunnel, /usr/bin/systemctl status ktvibes-tunnel
EOF
chmod 0440 "$tmp_sudoers"
visudo -cf "$tmp_sudoers"
install -m 0440 "$tmp_sudoers" "$SUDOERS_FILE"

cat <<'EOF'

Done. ktvibes-tunnel.service is installed but NOT enabled on boot.

Start a temporary Quick Tunnel (no Cloudflare account or domain needed):
  systemctl start ktvibes-tunnel
  journalctl -u ktvibes-tunnel -n 30 --no-pager
  curl -fsS http://127.0.0.1:8765/api/config

Stop it when karaoke is over:
  systemctl stop ktvibes-tunnel

Optional Named Tunnel: see /opt/ktvibes/app/deploy/tunnel/tunnel.env.example
EOF
