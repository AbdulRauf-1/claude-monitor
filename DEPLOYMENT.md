# Deploying the server

A small Linux server (1 vCPU, 1 GB RAM) is plenty for dozens of laptops. The
app is one Python process (standard library only) with a SQLite database; put
it behind a TLS proxy (Caddy below) so laptops reach it over HTTPS.

All names here are placeholders: `monitor.example.com`, the service user
`claudemon`, the code in `/opt/claude-usage-monitor`, the data in
`/var/lib/claude-usage-monitor`. Change them to yours.

## 1. Install

```bash
useradd --system --home /opt/claude-usage-monitor --no-create-home --shell /usr/sbin/nologin claudemon
install -d -o root -g root -m 755 /opt/claude-usage-monitor          # code: read-only to the service
install -d -o claudemon -g claudemon -m 750 /var/lib/claude-usage-monitor
# copy server/ (and, to build agent packages there, agent/, dist/, release.py) into /opt/claude-usage-monitor
chown -R root:root /opt/claude-usage-monitor
```

Generate the ingest token straight into the service's environment file, so it
never appears in the unit file or in `ps`:

```bash
umask 077
printf "CUM_TOKEN=%s\n" "$(openssl rand -hex 32)" > /etc/claude-usage-monitor.env
chmod 600 /etc/claude-usage-monitor.env
```

Set the admin password (as the service user, so the database stays owned by it):

```bash
sudo -u claudemon CUM_DB=/var/lib/claude-usage-monitor/usage.db \
    python3 /opt/claude-usage-monitor/server/auth.py set-password admin
```

The settings are listed in [README.md](README.md#1-run-the-server).

## 2. systemd

`deploy/claude-usage-monitor.service` runs the app on 127.0.0.1:8787;
`deploy/claude-usage-doctor.service` + `.timer` run the doctor every 10
minutes (database integrity, disk space, a nightly backup with 30 kept,
expired sessions purged, the HTTPS certificate, service restarts, the agent
release's fingerprint - shown on the Health page).

```bash
cp deploy/claude-usage-monitor.service deploy/claude-usage-doctor.service deploy/claude-usage-doctor.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now claude-usage-monitor claude-usage-doctor.timer
curl -s localhost:8787/api/health
journalctl -u claude-usage-monitor -f
```

On start, `db.init()` creates missing tables and `db.migrate()` adds any
columns introduced since the database was created.

## 3. Caddy (TLS)

`deploy/Caddyfile.example` serves the app on your domain with an automatic
Let's Encrypt certificate (the domain's DNS must point at the server; ports 80
and 443 open). The app has its own sign-in; agents use the token. Optionally
Caddy serves the agent package for download behind a separate download-only
basic-auth login (`/downloads/*`).

```bash
sudo -u caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl reload caddy
```

Firewall: only SSH (22) and Caddy (80, 443) need to be reachable; the app
listens on localhost.

```bash
ufw allow OpenSSH && ufw allow 80,443/tcp && ufw enable
```

## 4. Agents

Build the package with your server's address and token in
`dist/claude-usage-agent/config.json` (`python release.py --build-only`), send
`dist/claude-usage-agent.zip` to your people and have them run the installer
(README.md, "Install the agent on a laptop"). New versions:
`python release.py --bump patch --notes "..." --to-dir /var/lib/claude-usage-monitor/agent-release`
(signed with your release key - README.md, "Release signing"); agents install
them within ~15 minutes.

## 5. Backups and upgrades

The doctor makes a nightly backup with SQLite's online backup API into
`/var/lib/claude-usage-monitor/backups` (`CUM_BACKUP_DIR`). Never copy
`usage.db` while the service runs; copy a backup off the server.

To upgrade: back up the database, replace the code under
`/opt/claude-usage-monitor`, `systemctl restart claude-usage-monitor`.
Schema changes are applied by `db.migrate()` on start.
