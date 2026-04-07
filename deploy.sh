#!/usr/bin/env bash
# deploy.sh — sets up the LLM proxy on a fresh VPS (Ubuntu/Debian).
#
# Run as a user with sudo access — NOT as root directly:
#   chmod +x deploy.sh
#   ./deploy.sh
#
# What this script does, in order:
#   1. Creates a dedicated system user (llmproxy) with no login shell
#   2. Installs Python 3 and pip if missing
#   3. Copies the app to /opt/llm-proxy
#   4. Creates a Python virtualenv and installs dependencies into it
#   5. Guides you through creating the .env file
#   6. Installs and enables the systemd service
#   7. Optionally installs and configures nginx
#
# Re-running this script to UPDATE the app is safe — it replaces the app
# files and restarts the service without touching your .env or data/.

set -euo pipefail   # exit on error, undefined vars, or pipe failures

# ── Colours ───────────────────────────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[deploy]${NC} $*"; }
warn()  { echo -e "${YELLOW}[warn]${NC}  $*"; }
error() { echo -e "${RED}[error]${NC} $*"; exit 1; }

# ── Config ────────────────────────────────────────────────────────────────────
APP_DIR="/opt/llm-proxy"
APP_USER="llmproxy"
SERVICE_NAME="llm-proxy"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── 1. Preflight checks ───────────────────────────────────────────────────────
info "Checking requirements..."
[[ $EUID -eq 0 ]] && error "Do not run as root. Run as a sudo-capable user."
command -v sudo >/dev/null || error "sudo is required."

# ── 2. Install system dependencies ───────────────────────────────────────────
info "Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-pip python3-venv curl

# ── 3. Create dedicated service user ─────────────────────────────────────────
if ! id "$APP_USER" &>/dev/null; then
    info "Creating system user: $APP_USER"
    # --system: no login shell, no home dir password
    # --no-create-home: we control the working directory via WorkingDirectory=
    sudo useradd --system --no-create-home --shell /usr/sbin/nologin "$APP_USER"
else
    info "User $APP_USER already exists, skipping."
fi

# ── 4. Create app directory ───────────────────────────────────────────────────
info "Setting up $APP_DIR ..."
sudo mkdir -p "$APP_DIR/data"
sudo chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# Copy application code (but NOT .env or data/ — preserve existing config)
info "Copying application files..."
sudo rsync -a --exclude='.env' --exclude='data/' --exclude='venv/' \
    "$SCRIPT_DIR/" "$APP_DIR/"
sudo chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# ── 5. Python virtualenv ──────────────────────────────────────────────────────
info "Creating Python virtualenv..."
# We use a virtualenv rather than system pip to:
#   - isolate our dependencies from other Python projects on the server
#   - pin exact versions in requirements.txt without touching system Python
#   - allow `pip install` without sudo
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/venv"

info "Installing Python dependencies..."
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# ── 6. Environment configuration ─────────────────────────────────────────────
ENV_FILE="$APP_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
    info "No .env found — let's create one now."
    echo ""

    read -rp "  Admin password (min 12 chars): " ADMIN_PASS
    [[ ${#ADMIN_PASS} -lt 12 ]] && error "Password too short."

    # Generate a cryptographically random JWT secret
    JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
    info "Generated JWT_SECRET automatically."

    sudo tee "$ENV_FILE" > /dev/null <<EOF
ADMIN_PASSWORD=${ADMIN_PASS}
JWT_SECRET=${JWT_SECRET}
OLLAMA_URL=http://127.0.0.1:11434
BEHIND_PROXY=true
EOF
    sudo chmod 600 "$ENV_FILE"          # readable only by root
    sudo chown "$APP_USER:$APP_USER" "$ENV_FILE"
    info ".env created at $ENV_FILE"
else
    warn ".env already exists — skipping. Edit $ENV_FILE manually if needed."
fi

# ── 7. Systemd service ────────────────────────────────────────────────────────
info "Installing systemd service..."
sudo cp "$APP_DIR/llm-proxy.service" "/etc/systemd/system/${SERVICE_NAME}.service"
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME"
sudo systemctl restart "$SERVICE_NAME"

# Wait a moment and check if it actually started
sleep 2
if sudo systemctl is-active --quiet "$SERVICE_NAME"; then
    info "Service is running."
else
    error "Service failed to start. Run: journalctl -u $SERVICE_NAME -n 50"
fi

# ── 8. Optional: nginx ────────────────────────────────────────────────────────
echo ""
read -rp "Install and configure nginx? (y/N): " SETUP_NGINX
if [[ "${SETUP_NGINX,,}" == "y" ]]; then
    sudo apt-get install -y -qq nginx

    read -rp "  Your domain name (e.g. llm.example.com): " DOMAIN
    [[ -z "$DOMAIN" ]] && error "Domain is required for nginx setup."

    # Write nginx config with the real domain substituted in
    sudo sed "s/yourdomain.com/$DOMAIN/g" \
        "$APP_DIR/nginx.conf" \
        > "/tmp/${SERVICE_NAME}-nginx.conf"
    sudo mv "/tmp/${SERVICE_NAME}-nginx.conf" \
        "/etc/nginx/sites-available/${SERVICE_NAME}"
    sudo ln -sf \
        "/etc/nginx/sites-available/${SERVICE_NAME}" \
        "/etc/nginx/sites-enabled/${SERVICE_NAME}"
    # Remove the default nginx site so it doesn't conflict
    sudo rm -f /etc/nginx/sites-enabled/default

    sudo nginx -t && sudo systemctl reload nginx
    info "nginx configured for $DOMAIN"

    # Offer to get a TLS certificate
    echo ""
    read -rp "Get a free TLS cert from Let's Encrypt? (y/N): " SETUP_TLS
    if [[ "${SETUP_TLS,,}" == "y" ]]; then
        sudo apt-get install -y -qq certbot python3-certbot-nginx
        read -rp "  Your email (for cert renewal notices): " CERT_EMAIL
        sudo certbot --nginx -d "$DOMAIN" --email "$CERT_EMAIL" \
            --agree-tos --non-interactive
        info "TLS certificate installed. Auto-renewal is handled by certbot's systemd timer."
    fi
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN} Deployment complete!${NC}"
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo ""
echo "  App directory  : $APP_DIR"
echo "  Config file    : $ENV_FILE"
echo "  Database       : $APP_DIR/data/proxy.db"
echo "  Admin panel    : http://127.0.0.1:8000/admin  (or https://$DOMAIN/admin if nginx set up)"
echo ""
echo "  Useful commands:"
echo "    sudo systemctl status  $SERVICE_NAME   # check if running"
echo "    sudo systemctl restart $SERVICE_NAME   # restart after .env changes"
echo "    journalctl -u $SERVICE_NAME -f         # live logs"
echo ""
echo "  To update the app later, just re-run:  ./deploy.sh"
echo ""
