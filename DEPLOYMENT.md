# Drone Performance Calculator — Deployment Guide

This Flask app is designed to run on a small Hostinger VPS (or any Linux box).
The architecture: **gunicorn** runs Python, **nginx** sits in front for HTTPS and
static files, **systemd** keeps it alive across reboots.

Estimated time: 30 minutes if you've used a VPS before.


## 1. What you need

- A VPS — Hostinger KVM 1 (~$5/mo) is more than enough for the first thousand users.
- A domain pointed at the VPS (an A record from `app.example.com` to your VPS IP).
- SSH access as root (or a sudo user).


## 2. First-time server setup

```bash
# As root or with sudo
apt update && apt upgrade -y
apt install -y python3 python3-venv python3-pip nginx git certbot python3-certbot-nginx ufw

# Lock down the firewall before opening services
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable

# Dedicated user — never run a web app as root
adduser --system --group --home /opt/drone drone
```


## 3. Install the app

```bash
# Copy the drone_webapp folder onto the server. Either:
#   scp -r drone_webapp/ root@your.vps.ip:/opt/drone/
# or push to a git repo and clone it:
#   sudo -u drone git clone https://github.com/you/drone-app.git /opt/drone/app

cd /opt/drone/app   # adjust path to wherever drone_webapp landed
sudo -u drone python3 -m venv venv
sudo -u drone venv/bin/pip install --upgrade pip
sudo -u drone venv/bin/pip install -r requirements.txt
```


## 4. Generate a real secret key and create `.env`

```bash
# Generate a 256-bit secret
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Create `/opt/drone/app/.env` (owned by the `drone` user, mode `600`):

```
SECRET_KEY=<paste the hex string from above>
FLASK_ENV=production
```

```bash
chown drone:drone /opt/drone/app/.env
chmod 600 /opt/drone/app/.env
```

The app reads `SECRET_KEY` and `FLASK_ENV` from the environment via `os.environ`.
Set `FLASK_ENV=production` so secure cookies are turned on.


## 5. Initialise the database

```bash
cd /opt/drone/app
sudo -u drone bash -c 'set -a; source .env; set +a; venv/bin/flask --app app:app init-db'
```

The command will:
1. Create `instance/drone.db` (SQLite)
2. Seed the component database (motors, ESCs, batteries, props, airframes)
3. Prompt you for an admin email / password / name

**That admin account is how you reach `/admin` later — pick a strong password.**


## 6. systemd service (gunicorn)

Save this as `/etc/systemd/system/drone.service`:

```ini
[Unit]
Description=Drone Performance Calculator (gunicorn)
After=network.target

[Service]
User=drone
Group=drone
WorkingDirectory=/opt/drone/app
EnvironmentFile=/opt/drone/app/.env
ExecStart=/opt/drone/app/venv/bin/gunicorn \
    --workers 3 --bind 127.0.0.1:8000 \
    --access-logfile - --error-logfile - \
    app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then:

```bash
systemctl daemon-reload
systemctl enable --now drone.service
systemctl status drone.service     # should be active (running)
```


## 7. nginx reverse proxy

Save this as `/etc/nginx/sites-available/drone`:

```nginx
server {
    listen 80;
    server_name app.example.com;     # <-- change to your domain

    client_max_body_size 2m;

    # Static assets served directly by nginx
    location /static/ {
        alias /opt/drone/app/static/;
        expires 7d;
    }

    # Everything else proxies to gunicorn
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Enable it:

```bash
ln -s /etc/nginx/sites-available/drone /etc/nginx/sites-enabled/drone
rm /etc/nginx/sites-enabled/default     # optional
nginx -t && systemctl reload nginx
```


## 8. HTTPS with Let's Encrypt

```bash
certbot --nginx -d app.example.com
```

Pick "redirect HTTP to HTTPS" when asked. Certificates renew automatically via
the systemd timer that certbot installs.

Once HTTPS is live, the app's `SESSION_COOKIE_SECURE = True` (because
`FLASK_ENV=production`) means the session cookie will only be sent over TLS.


## 9. Smoke test

- `https://app.example.com/` should show the landing page.
- Sign up a throwaway account → redirected to `/calculator`.
- Run a calculation → result cards populate.
- Save a project → reappears in the side panel after refresh.
- Export PDF → downloads `drone_spec_sheet.pdf`.
- Log in as the admin user → `/admin` and `/admin/components` work.


## 10. Backups

Two things matter: the SQLite database and the secret key.

```bash
# Daily DB backup (cron)
0 3 * * * cp /opt/drone/app/instance/drone.db /var/backups/drone-$(date +\%F).db
```

Rotate or off-site them however you prefer (rclone to B2/S3 is cheap).


## 11. Updating the app

```bash
cd /opt/drone/app
sudo -u drone git pull              # if you used git
sudo -u drone venv/bin/pip install -r requirements.txt
systemctl restart drone.service
```

If you change models, do a `flask --app app:app init-db` again — but note
`init-db` only seeds when the table is empty, it won't migrate. For real schema
changes add Flask-Migrate.


## 12. Going to paid tier later

The `User` model already has an `is_paid` boolean. Wire Stripe Checkout to a
webhook that sets `is_paid = True` for the matching email. Then guard premium
features with:

```python
if not current_user.is_paid:
    abort(402)
```

The architecture is ready for it — no schema changes required.


## 13. Things to keep an eye on

- `journalctl -u drone -f` — live app logs
- `journalctl -u nginx -f` — proxy / TLS logs
- `df -h` — SQLite grows slowly; the audit log (`CalcLog` table) is append-only
- Rate limits live in app.py via Flask-Limiter (`memory://` storage). For a
  multi-worker deployment switch to `redis://` if you grow.


## Troubleshooting

| Symptom | Probable cause |
|---|---|
| 502 Bad Gateway | gunicorn died — `journalctl -u drone -n 100` |
| Static files 404 | `alias` path in nginx wrong, or permissions on `/opt/drone/app/static` |
| CSRF errors after login | Session cookie blocked — check `FLASK_ENV=production` only when behind HTTPS |
| Admin user lost | Re-run `flask init-db` (it only re-prompts if no admin exists) |
| Rate limit 429 in dev | Restart the process — limits live in memory |
