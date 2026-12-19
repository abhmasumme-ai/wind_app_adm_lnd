# Deployment

This project uses a Windows desktop app and a separate public relay service. The relay serves the landing page and a separate System Admin panel, validates app accounts against PostgreSQL, and provides REST/WebSocket endpoints. System Admin accounts control the database, global token, and user access, and can also sign in to the desktop app with owner service keys. Managed accounts are regular users; System Admin desktop sessions do not gain account self-service access. System Admin credentials can also use the landing page's regular Log in form to obtain a short-lived, download-only installer token.

The examples in this guide target an Ubuntu 24.04 DigitalOcean Droplet with Caddy and PostgreSQL. They are templates, not a deployment to a live server. Replace every example domain and password before use.

## Test locally first

From the project directory on Windows:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe .\desktop.py
```

The workspace launcher can start a local relay when its selected app config points to a loopback relay URL. The relay reads the workspace `.env`; `DATABASE_URL` must point to a reachable test database. Use the same test database for landing-page signup, System Admin, and desktop login.

Open the landing page at `http://127.0.0.1:8443/` and the System Admin panel at `http://127.0.0.1:8443/admin` when the configured local relay port is 8443. Sign in with the System Admin credentials to configure the global EntitySports token before testing the desktop live feed. Do not use production credentials or a production database for local tests.

The desktop click limit is warning-only: each completed click is reported to the local monitor asynchronously. Reaching the limit or detecting a match mismatch logs a warning but does not block or cancel clicks; do not treat it as an enforcement control. Setting the limit to `0` disables the count threshold warning, but click observations continue.

## Droplet prerequisites

- Ubuntu 24.04 LTS and a domain whose DNS points to the Droplet.
- A PostgreSQL database reachable from the Droplet. A managed database is recommended; a local PostgreSQL service is also supported through `DATABASE_URL`.
- Caddy installed and allowed to receive inbound TCP traffic on ports 80 and 443.
- Port 8443 should remain bound to loopback and should not be exposed publicly.

Install Python tooling:

```sh
sudo apt update
sudo apt install -y python3 python3-venv python3-pip
```

Install Caddy using its official Ubuntu package repository.

Create a restricted service account and directories:

```sh
sudo useradd --system --home /opt/dms --create-home --shell /usr/sbin/nologin dms
sudo install -d -o dms -g dms /opt/dms/app /opt/dms/app/downloads
sudo install -d -o dms -g dms -m 700 /opt/dms/app/logs
sudo install -d -o dms -g dms -m 750 /var/lib/dms/landing-media
sudo install -d -o root -g dms -m 750 /etc/dms
```

Upload the relay application files to `/opt/dms/app`:

- `server.py`, `auth_store.py`, and `entity_stream.py`
- `landing.html`, `landing.css`, `landing.js`, `landing-logo.png`, `company-logo-mark.svg`, and the complete `brand_assets/` directory
- `admin.html`, `admin.css`, and `admin.js`
- `requirements-relay.txt`
- The `deploy` directory containing the systemd and Caddy templates.

Do not upload `.env`, the local `config.json`, `.venv`, or local account/key files as part of the application bundle. Transfer `users.json` only if legacy user-key authentication is still required; database-based app accounts do not use it. Paid-plan service keys are database-backed, and legacy `service_keys.json` keys are not accepted.

If legacy `users.json` authentication is enabled, the relay runs as the `dms` user and must be able to read that file without being able to modify it. After securely transferring it, set root ownership with read-only access for the `dms` group:

```sh
sudo chown root:dms /etc/dms/users.json
sudo chmod 640 /etc/dms/users.json
```

Install the relay's server-only dependencies:

```sh
sudo -u dms python3 -m venv /opt/dms/venv
sudo -u dms /opt/dms/venv/bin/pip install --upgrade pip
sudo -u dms /opt/dms/venv/bin/pip install -r /opt/dms/app/requirements-relay.txt
```

## Configure the relay

Copy `deploy/relay.env.example` to `/etc/dms/relay.env`, edit it, then secure it:

```sh
sudo install -o root -g root -m 600 deploy/relay.env.example /etc/dms/relay.env
sudoedit /etc/dms/relay.env
```

Set these values:

- `APP_ENV=production`
- `HOST=127.0.0.1` and `PORT=8443`
- `DATABASE_URL` for the PostgreSQL database. URL-encode special characters in the username or password.
- `ALLOWED_ORIGINS` to the exact HTTPS origin, for example `https://your-domain.example`; do not use `*` in production.
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM` for outbound password-reset email. Use `SMTP_SECURITY=starttls` with port `587`, or `SMTP_SECURITY=ssl` with port `465`. Use the credentials for a mail provider or SMTP relay; never put these credentials in frontend files.
- `BOOTSTRAP_ADMIN_USERNAME`, `BOOTSTRAP_ADMIN_EMAIL`, and `BOOTSTRAP_ADMIN_PASSWORD` together for the initial System Admin account. These legacy-compatible variable names provision the internal `project_admin` role, displayed as System Admin. Use that account in the landing page's regular Log in form; the server recognizes the role and issues a one-time installer-only token that expires after five minutes. The full System Admin session is never sent to the landing page. The account password is stored as a hash in the database, and changing these environment values after the account has been created does not change its database password. Keep the `.env` private; these values are never exposed to the website.
- `ES_PUSH_ENABLED=0`; the desktop `main.py` process owns the EntitySports push connection.
- `ES_REST_TOKEN` if the relay's EntitySports REST match endpoints are required.
- `APP_INSTALLER_FILE` to the final Windows installer path.
- `LANDING_MEDIA_DIR=/var/lib/dms/landing-media` for uploaded landing-page logos, tutorial screenshots, payment QR images, and demo videos. Back up this directory and keep it on persistent storage.
- The default landing-page video is `landing_media/demo_video.mp4` (the enhanced workflow video with the SpiderX music track replacing its original audio). Admin keeps separate `home_video_url` and `demo_video_url` uploads: the Home preview is muted and loops, while Watch app demo opens its own player. The Windows-app tutorial screenshots are the `*.png` files referenced by `DEFAULT_LANDING_CONTENT` in `auth_store.py`; the control-panel guides use separate section crops with red numbered callouts. If `LANDING_MEDIA_DIR` points outside the app directory, copy this video and the tutorial screenshots into that directory or they will return 404. The market-label explainer and screenshot gallery are no longer referenced by the landing page.
- On first read, recognized old default demo-video URLs migrate to `demo_video.mp4`, and older content without a Home video copies its previous demo video into the Home slot. Tutorial defaults are updated only when they still match recognized defaults; custom tutorial content and custom uploaded video URLs are preserved.
- `SERVICE_KEY_ENCRYPTION_KEY` to a persistent Fernet key. Generate one with
  `python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`.
  Configure it before generating System Admin keys or approving purchases. Keep it private and backed up; losing or changing it makes already-issued purchased or System Admin service keys unreadable.
- `USERS_FILE` to a securely provisioned file only if legacy user-key authentication is still required.

The global EntitySports push token can be entered only from the System Admin panel. An optional `ES_PUSH_TOKEN` environment value seeds the database only when that setting is empty; it is not required when the System Admin panel is used.

The System Admin panel includes a read-only VPS Relay Output viewer. It shows the last 300 application log lines and refreshes every five seconds; it does not execute shell commands or display system-wide/Caddy logs. The relay rotates its private log file at 2 MiB with three backups. The service unit allows writes only to `/opt/dms/app/logs`. To use this feature, deploy the updated `server.py`, `admin.html`, `admin.css`, `admin.js`, and `deploy/dms-relay.service`; create the logs directory as shown above, then reload systemd and restart the service:

```sh
sudo systemctl daemon-reload
sudo systemctl restart dms-relay
sudo systemctl status dms-relay --no-pager -l
```

For Caddy, PostgreSQL, or other system-level output, continue using SSH with `journalctl`; those logs are intentionally not exposed in the web panel.

Managed desktop and landing-page accounts use only the `user` role. The internal `project_admin` role is displayed as System Admin and controls the `/admin` database panel; it can also sign in to the desktop app. In System Admin → User management, reveal/generate permanent, account-bound service keys for Delivery, Wicket, and Batsman; use each key in its matching desktop engine. These keys work only with the System Admin desktop session. Regular users still receive category-specific keys only after System Admin approves a paid plan. System Admin also controls the global EntitySports token and managed users. On upgrade, if no System Admin exists, the migration promotes the oldest active existing Admin account to System Admin and revokes its old sessions; all remaining App Admin accounts are demoted to regular users.

Existing database users default to one active desktop device. After the user consents to sharing the device MAC, the first successful desktop login registers it. Signing in on a different device automatically revokes the previous desktop sessions and updates the registered MAC; no System Admin approval is needed for this switch. The desktop app checks its relay session every 15 seconds and signs out locally, closes its push connection, and stops its clickers after the relay revokes that session. In System Admin → Users → Edit, enable “Allow the same service key on up to 3 devices simultaneously” to approve up to three active devices for that account. A fourth distinct device is rejected while all three approved device slots are in use. Turning off that approval revokes active sessions on non-primary devices. Account owners can also delete their registered device from the landing page, and System Admin can clear, add, or replace a user's registered device from the System Admin panel.

The MAC check is a device restriction, not tamper-proof identity: a determined user can spoof a MAC address, and network adapter changes may trigger a device switch. The app asks for consent before sending the MAC address to the relay; the relay records the consent timestamp. Password recovery and account device switching update the database directly without System Admin approval; password recovery also revokes existing sessions.

The relay's startup migration adds account profile images, subscription dates, device-MAC consent timestamps, one-time device claims, plan payment requests, and user-owned service keys. System Admin can edit and save landing-page sections independently, including Home, User Management, Plans, Download, Tutorials, and Contacts. In Admin → Payments, configure user payment methods and review submitted payments; approve a request only after checking its proof to issue service keys. Features, footer/policies, and the Home/demo video uploads also have independent save controls. Brand logos are selected automatically by the built-in method ID, so admins only provide links or payment QR images. Visa, Mastercard, Binance, Telegram, and WhatsApp icons are bundled from the CC0 Simple Icons collection; email and live-chat symbols are generic project assets. Brand marks remain owned by their respective companies and their display does not imply endorsement. Include `brand_assets/` when deploying the relay. Public plan prices and order amounts are read from the same saved configuration; payment proof is still checked manually before keys are issued.

Password recovery is initiated from the landing-page Log in form or the desktop app's `Forgot password?` link. After an email address is submitted, the relay sends a six-digit code to the registered email. The user enters that code and a new password on the landing page. Codes expire after 10 minutes, allow up to five attempts per code, and are stored as hashes; each reset request allows at most three code emails. A successful confirmation changes the password and revokes existing sessions. Production startup requires the SMTP settings above. Configure an SMTP provider before deploying this feature; the relay does not send reset codes when SMTP is unavailable.

The initial default USD price matrix is:

| Service keys | 1 month | 3 months | 6 months | 12 months |
| --- | ---: | ---: | ---: | ---: |
| 1 | $120 | $300 | $650 | $1,100 |
| 2 | $220 | $600 | $1,300 | $2,200 |
| 3 | $300 | $800 | $1,500 | $2,800 |

Users select one different engine category per key, pay using an enabled System Admin-configured payment method, and submit a transaction reference plus a JPEG, PNG, or WebP screenshot (up to 3 MiB). System Admin manually reviews each request. Approval creates category-specific keys that are bound to the purchasing account and expire after the selected calendar-month duration; another account cannot use them. Keys are encrypted in PostgreSQL and shown only in that account's landing-page section. Set `SERVICE_KEY_ENCRYPTION_KEY` before approving payments; the same key must survive restarts. Payment screenshots and landing-page text/settings are stored in PostgreSQL. Uploaded landing media is stored under `LANDING_MEDIA_DIR` and must persist across deploys/restarts; uploads are limited to 5 MiB for images and 100 MiB for MP4/WebM videos. Payment providers are configuration links/instructions only; there is no automated gateway confirmation or webhook in this workflow.

Plan requests and their payment proof are stored in PostgreSQL as pending until System Admin review. The relay creates the purchased service keys only when it approves a request, and service-key validation and installer downloads require an active database-owned key. Legacy `service_keys.json` keys are not accepted. The System Admin's separate, short-lived download token is intentional. The existing desktop account subscription display and legacy monthly/yearly subscription controls remain separate; this purchase flow grants service keys and does not change those legacy account dates. Profile images accept JPEG, PNG, or WebP up to 2 MiB and are stored in PostgreSQL. Deploy the updated `server.py`, `auth_store.py`, `main.py`, `brand_assets/`, landing-page files, and admin files to the relay separately from the Windows installer.

## Start the systemd service

Install and enable the provided unit:

```sh
sudo install -m 644 deploy/dms-relay.service /etc/systemd/system/dms-relay.service
sudo systemctl daemon-reload
sudo systemctl enable --now dms-relay
sudo systemctl status dms-relay
```

The production startup check refuses to run without `DATABASE_URL` or with wildcard/empty `ALLOWED_ORIGINS`.

## Configure HTTPS and WebSockets

Replace `your-domain.example` in `deploy/Caddyfile.example` with the real domain, then install it as `/etc/caddy/Caddyfile`:

```sh
sudo install -m 644 deploy/Caddyfile.example /etc/caddy/Caddyfile
sudoedit /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Caddy obtains and renews TLS certificates automatically when DNS and ports 80/443 are correctly configured.

Caddy's reverse proxy supports WebSocket upgrades, including the relay's `/relay` endpoint. Verify the service:

```sh
curl --fail https://your-domain.example/health
```

The landing page and System Admin panel should be available at `/` and `/admin`. To verify installer availability, sign in on the landing page with an account that has an active, approved service key; its Download section should report that the installer is ready. The `/api/app/download-info` endpoint requires that account's bearer token, so an unauthenticated request is expected to return `401`.

## Build and publish the Windows installer

Build the installer on Windows after the real domain and HTTPS endpoint are ready:

```powershell
.\build_installer.ps1 -RelayUrl "wss://your-domain.example/relay"
```

The installer is written to `downloads/DarkMullingSystemSetup.exe`. Upload it to the path configured by `APP_INSTALLER_FILE` on the Droplet, then restart the relay:

```sh
sudo systemctl restart dms-relay
```

The installer must be built with the hosted relay URL; a local `127.0.0.1` URL will not work for users' PCs.

## Secret handling

Keep `/etc/dms/relay.env` and any legacy `users.json` outside the public web root and restrict their file permissions. Never commit `.env`, `config.json`, user/key files, or credentials. Rotate any credential that has been exposed.

Because the selected direct-main design sends the global EntitySports token to the authenticated desktop process, a technically capable app user can extract that token from their own machine or network traffic. This design keeps the token out of the web UI but cannot make it secret from desktop users. If the EntitySports token must remain private, the relay must own the upstream WebSocket connection and forward only normalized match data instead.

