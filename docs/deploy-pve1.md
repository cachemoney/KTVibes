# Deploying KTVibes to the `pve1` LXC

[`.github/workflows/deploy-pve1.yml`](../.github/workflows/deploy-pve1.yml) runs on every push to `main` and on manual `workflow_dispatch`:

1. **`test` (`ubuntu-latest`)** — installs locked dependencies with CPU PyTorch (`uv sync --locked --no-group cu128 --group cpu`) and runs `pytest`.
2. **`deploy` (`[self-hosted]`)** — SSHes from the self-hosted `pve1` runner LXC to `ktvibes@192.168.1.70`, checks out the pushed SHA in `/opt/ktvibes/app`, runs `uv sync --locked --no-group cu128 --group cpu`, restarts `ktvibes.service`, and verifies `http://192.168.1.70:8765/api/state`.

## One-time setup

Perform these steps once after provisioning the `ktvibes` LXC on `pve1`.

### 1. Register the self-hosted runner on `cachemoney/KTVibes`

Ensure the `pve1` runner LXC is registered against `cachemoney/KTVibes` (Settings → Actions → Runners) so jobs targeting `runs-on: [self-hosted]` are picked up. Verify with:

```bash
gh api repos/cachemoney/KTVibes/actions/runners --jq '.runners[] | {name, status, labels: [.labels[].name]}'
```

### 2. Generate an SSH deploy keypair

On your workstation (or the runner LXC):

```bash
ssh-keygen -t ed25519 -N "" -C "ktvibes-deploy" -f /tmp/ktvibes_deploy
```

### 3. Configure SSH and passwordless service restart on the `ktvibes` LXC

Run on `pve1` (replace `<ctid>` with the `ktvibes` container ID, and paste the contents of `/tmp/ktvibes_deploy.pub` into `PUBKEY`):

```bash
CTID=<ctid>
PUBKEY="ssh-ed25519 AAAA... ktvibes-deploy"

# Ensure OpenSSH server is installed and running
pct exec "$CTID" -- bash -euo pipefail -c '
  apt-get update -o DPkg::Lock::Timeout=120
  apt-get install -y -o DPkg::Lock::Timeout=120 openssh-server sudo
  systemctl enable --now ssh
'

# Authorize the deploy key for the ktvibes service user
pct exec "$CTID" -- bash -euo pipefail -c "
  install -d -m 0700 -o ktvibes -g ktvibes /opt/ktvibes/.ssh
  printf '%s\n' '$PUBKEY' >> /opt/ktvibes/.ssh/authorized_keys
  chown ktvibes:ktvibes /opt/ktvibes/.ssh/authorized_keys
  chmod 0600 /opt/ktvibes/.ssh/authorized_keys
"

# Allow ktvibes to restart/check only ktvibes.service without a password
pct exec "$CTID" -- bash -euo pipefail -c '
  cat > /etc/sudoers.d/ktvibes-deploy <<EOF
ktvibes ALL=(root) NOPASSWD: /usr/bin/systemctl restart ktvibes, /usr/bin/systemctl status ktvibes
EOF
  chmod 0440 /etc/sudoers.d/ktvibes-deploy
  visudo -cf /etc/sudoers.d/ktvibes-deploy
'
```

### 4. Add the `DEPLOY_SSH_KEY` secret to `cachemoney/KTVibes`

```bash
gh secret set DEPLOY_SSH_KEY --repo cachemoney/KTVibes < /tmp/ktvibes_deploy
rm -f /tmp/ktvibes_deploy /tmp/ktvibes_deploy.pub
```

Optional repository variables (Settings → Secrets and variables → Actions → Variables) if the target ever changes from the defaults:

| Variable | Default |
|---|---|
| `DEPLOY_HOST` | `192.168.1.70` |
| `DEPLOY_USER` | `ktvibes` |

### 5. Verify end-to-end

Merge the deploy workflow to `main` (or trigger it manually):

```bash
gh workflow run deploy-pve1.yml --repo cachemoney/KTVibes
```

Both `Pytest gate` and `Deploy to ktvibes LXC` should finish green, with the final step printing the JSON from `http://192.168.1.70:8765/api/state`.

## Temporary Guest Access (Cloudflare Tunnel)

If guests are on an isolated guest Wi-Fi SSID (e.g. `Diversey_Guest`) that cannot reach `192.168.1.70`, run an on-demand Cloudflare Tunnel on the LXC so phones connect over HTTPS without changing router settings or exposing your LAN.

> **Note:** Cloudflare Tunnels use **`cloudflared`** (not `wrangler`, which manages Workers/Pages). Quick Tunnel mode requires **no Cloudflare account, login, or domain**.

### One-time setup on the LXC

After this repo is deployed to `/opt/ktvibes/app`, run as root inside the container (from `pve1`):

```bash
pct exec <ctid> -- bash /opt/ktvibes/app/deploy/tunnel/install-tunnel.sh
```

This installs `cloudflared` from Cloudflare's official APT repository, installs `ktvibes-tunnel.service` (intentionally **not** enabled on boot), and configures passwordless `systemctl start/stop/status ktvibes-tunnel` for the `ktvibes` user.

### Starting and stopping a karaoke session

Start the tunnel when guests arrive (auto-stops after 6 hours via `RuntimeMaxSec=6h` so unauthenticated KTVibes is never left exposed):

```bash
pct exec <ctid> -- systemctl start ktvibes-tunnel
curl -fsS http://192.168.1.70:8765/api/config
```

`ktvibes tunnel` writes the active `https://<random>.trycloudflare.com/remote` URL to `/var/lib/ktvibes/cache/remote-url`. The running `ktvibes.service` detects the file within ~1 second and broadcasts the new URL — both the web `/tv` page and the Apple TV `KTVibesTV` app update their QR codes live with **no restart of `ktvibes.service`**.

Inspect logs if needed:

```bash
pct exec <ctid> -- journalctl -u ktvibes-tunnel -n 40 --no-pager
```

Stop the tunnel when done (clears `remote-url` and reverts QR codes back to the LAN address):

```bash
pct exec <ctid> -- systemctl stop ktvibes-tunnel
```

### Optional Named Tunnel (fixed custom domain)

If you want a stable hostname instead of a random `trycloudflare.com` URL:

1. Create a tunnel in Cloudflare Zero Trust → Networks → Tunnels and add a Public Hostname pointing to `http://127.0.0.1:8765`.
2. Create `/etc/ktvibes/tunnel.env` (see [`deploy/tunnel/tunnel.env.example`](../deploy/tunnel/tunnel.env.example)):

```bash
CLOUDFLARED_TUNNEL_TOKEN=<tunnel-token>
KTVIBES_TUNNEL_URL=https://ktv.example.com
# Optional if UDP/QUIC is blocked:
# KTVIBES_TUNNEL_PROTOCOL=http2
```

3. Lock down permissions and restart `ktvibes-tunnel`:

```bash
chown root:ktvibes /etc/ktvibes/tunnel.env
chmod 0640 /etc/ktvibes/tunnel.env
systemctl restart ktvibes-tunnel
```

The token is passed to `cloudflared` via the `TUNNEL_TOKEN` environment variable (never on the command line).
