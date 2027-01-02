# Deploying ShortTrace

This sets up ShortTrace on one Linux server with Docker. Run all commands from the project folder.
`./scripts/prod` is Docker Compose with the production file and your `.env.prod`.

## Before you start

You need:

- A Linux server with a public IPv4 address, [Docker Engine and Compose](https://docs.docker.com/engine/install/)
  and git. Start with 4 GB of memory and 40 GB of disk. This is an estimate: watch
  `docker stats` and `df -h` and adjust.
- A PostgreSQL 17 database with `pgvector`. The settings are written for [Neon](https://neon.com),
  which has both. Put it in the region closest to your server, because every new visit asks it.
- A domain name for the short links, such as `links.example.com`.
- An email address that site owners can use to ask for removals.
- A webhook address for alerts, such as a Slack or Discord channel.
- Storage somewhere else for copies of the backups.

## 1. DNS and firewall

1. Add an **A record** that points your domain at the server.
2. Add an **AAAA record** only if you have turned on IPv6 in Docker. Without that, all IPv6 visitors
   appear to come from one address and share one rate limit.
3. Open ports 80 and 443 to everyone, and SSH only to yourself. Do not open any other port.

Wait until `dig +short links.example.com` shows your server. Certificates need this.

## 2. Settings

```bash
git clone https://github.com/PraneetNS/urlpro.git shorttrace
cd shorttrace
cp .env.prod.example .env.prod
chmod 600 .env.prod
openssl rand -hex 24   # run twice: once for ADMIN_TOKEN, once for BACKUP_ENCRYPTION_KEY
nano .env.prod
```

| Setting | What to enter |
|---|---|
| `SITE_DOMAIN` | Your domain, without `https://` |
| `DATABASE_URL` | Neon's **pooled** address (the host contains `-pooler`), starting with `postgresql+psycopg://` |
| `DIRECT_DATABASE_URL` | The same without `-pooler`. Used for database changes and backups |
| `ADMIN_TOKEN` | The first random value. It opens `/admin` |
| `BACKUP_ENCRYPTION_KEY` | The second random value. It encrypts every backup |
| `REMOVAL_CONTACT_EMAIL` | An address someone reads |
| `BOT_CONTACT_URL` | `https://<your domain>/privacy` |
| `ALERT_WEBHOOK_URL` | Your Slack, Discord or other webhook |

Keep a copy of `.env.prod` in a password manager. It is not part of the backups, and git ignores it.
**Without `BACKUP_ENCRYPTION_KEY`, nobody can read your backups, including you.**

## 3. Start

```bash
./scripts/prod up -d --build
./scripts/prod ps -a
```

The first build takes several minutes. Afterwards `migrate` should show `Exited (0)` and everything
else `Up`. If something keeps restarting, read its log: `./scripts/prod logs api`. The app refuses
to start with weak passwords or missing contacts and says which setting is wrong.

## 4. Check it

```bash
curl https://links.example.com/health                                          # "database":"ok"
./scripts/prod exec worker uv run --frozen --no-dev python -m worker.alerts    # sends a test alert
ls -l backups                                                                  # the first backup
```

Then in a browser:

1. Create a link, open it, and open its receipt at `/{code}+`.
2. Sign in at `/admin` with `ADMIN_TOKEN`.
3. Check that `/privacy` shows your removal address.

Also set up an outside uptime check on `https://<your domain>/live`. The built-in alerts cannot
tell you when the whole server is down. Do not use `/health` or `/ready` for this: they ask the
database, so Neon could never go to sleep and you would pay for it around the clock.

## 5. Backups

The `backup` service saves the database to `./backups` when it first starts and then every 24 hours,
and keeps 14 days. Change this with `BACKUP_INTERVAL_HOURS` and `BACKUP_RETENTION_DAYS`. You get an
alert if the newest backup is more than two hours overdue. The first check runs an hour after the
worker starts.

Backups contain email addresses and private page text. They are encrypted when
`BACKUP_ENCRYPTION_KEY` is set, and the `backup` log warns you when it is not.

### Copy them off the server

A backup on the same server is lost with the server, so do this before launch. Copies are made with
[rclone](https://rclone.org/overview/), which supports S3, Backblaze, Google Drive, SFTP and others.

1. Create the remote:

   ```bash
   docker run --rm -it -v "$PWD/rclone:/config/rclone" rclone/rclone:1 config
   ```

   Add your storage and name it `offsite`. The copies are as encrypted as the backups are, so set
   `BACKUP_ENCRYPTION_KEY` first.
2. Set these in `.env.prod`:

   ```
   BACKUP_OFFSITE_REMOTE=offsite:shorttrace-backups
   COMPOSE_PROFILES=offsite
   ```

3. Apply and check:

   ```bash
   ./scripts/prod up -d
   ./scripts/prod logs offsite
   ./scripts/prod exec offsite rclone ls offsite:shorttrace-backups
   ```

New backups are copied within 15 minutes, and you get an alert if copying stops. Nothing is ever
deleted from the remote, so set an expiry rule there.

### Prove that a backup works

Do this before launch and then once a month. It restores into a temporary database and does not
touch the live site:

```bash
./scripts/restore_db.sh --check receipts_20270101T000000Z.dump.enc
```

### Restore

```bash
./scripts/restore_db.sh receipts_20270101T000000Z.dump.enc
```

It asks before doing anything. Everything saved after that backup disappears from the live site, and
visitors may see errors for a moment. The backup is read and checked first, and then everything is
replaced in one step, so a broken file or a wrong key changes nothing.

There is no way back from a restore that worked, so run `./scripts/backup_db.sh` first. Neon can also
take the database back to an earlier moment from its own console.

### Move to a new server

The database is not on the server, so follow steps 1 to 3 on the new one with the same `.env.prod`,
then point the DNS record at it. Stop the old server soon after: both work from the same database.

Not in the backups: `.env.prod`, `rclone/`, `geoip/`, certificates (issued again by themselves) and
clicks that were not counted yet.

## 6. Updates

```bash
git rev-parse --short HEAD     # note this in case you need to go back
./scripts/backup_db.sh         # note the file name
git pull
./scripts/prod up -d --build
./scripts/prod ps -a
```

Database changes are applied automatically. Expect a short interruption while containers restart.

To go back to the version before, restore the backup from just before the update as well, because
older code may not understand a newer database:

```bash
git checkout <the version you noted>
./scripts/prod build
./scripts/restore_db.sh <the backup you noted>
./scripts/prod up -d
```

## 7. Optional features

### Email

Used for password resets and for "Watch by email". Without it, people who forget their password lose
their account. Any provider with SMTP works,
such as Resend, Postmark, Amazon SES or Mailgun.

1. Add your domain at the provider and create the SPF and DKIM DNS records it asks for. Without
   them, the emails are likely to land in spam.
2. Copy its SMTP details into `.env.prod`:

   ```
   SMTP_HOST=smtp.example.com
   SMTP_PORT=587
   SMTP_SECURITY=starttls
   SMTP_USERNAME=...
   SMTP_PASSWORD=...
   SMTP_FROM=ShortTrace <no-reply@links.example.com>
   ```

   Some hosting companies block outgoing mail ports. If the test below times out, try the
   provider's other port, or ask your host to open it.
3. Apply it and send yourself a test:

   ```bash
   ./scripts/prod up -d
   ./scripts/prod exec api uv run --frozen --no-dev python -m app.mailer you@example.com
   ```

The sign-in page then shows "Forgot password?". You get an alert if emails cannot be sent.

### Others

- **Custom domains**: users add them at `/developer`. Their DNS must point to this server. The
  certificate is issued on the first visit.
- **Country rules**: put a MaxMind-format city database in `./geoip` and set `GEOIP_DB_PATH`.
- **Threat feeds**: set `THREAT_FEEDS`. Feed status is at `/api/admin/threat-feeds`.
- **CDN caching**: set the `EDGE_` settings. Clicks answered by the CDN are not counted.

Check the licence of any GeoIP database or feed first. Apply changes to `.env.prod` with
`./scripts/prod up -d`.

## 8. When something is wrong

| What you see | What to do |
|---|---|
| Browser certificate error | Check the DNS record and port 80, then `./scripts/prod logs proxy` |
| `/health` says `"database":"error"` | Look at the Neon console, and check both database addresses in `.env.prod` |
| Snapshots stay pending | `./scripts/prod logs worker`; the queue is shown at `/admin` |
| Clicks are not counted | `./scripts/prod logs analytics redis` |
| Backup alert | `./scripts/prod logs backup offsite` and `df -h` |
| A link was blocked by mistake | Unblock it by its code at `/admin` |

- **Changing the admin token**: edit `ADMIN_TOKEN` and run `./scripts/prod up -d`.
- **Changing the database password**: reset it in the Neon console, put it in both addresses in
  `.env.prod` and run `./scripts/prod up -d`.
- **Never run** `./scripts/prod down -v`. The `-v` deletes the certificates and clicks that were not
  counted yet.

## Launch checklist

- [ ] `/health` is fine over `https`, and an outside uptime check watches `/live`
- [ ] The test alert arrived
- [ ] Backups reach the other storage, and `restore_db.sh --check` passed
- [ ] `.env.prod` is in a password manager
- [ ] A password reset email arrives, and not in the spam folder
- [ ] You watched a link by email, and the confirmation arrived
- [ ] The removal address is read by someone
- [ ] Only ports 22, 80 and 443 are open

Known limit: everything but the database runs on one server, so if it is down, so are your links.
