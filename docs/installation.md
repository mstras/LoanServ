# Installation

This guide covers a production install with Docker Compose, running behind HTTPS, installing LoanServ as an app, running it locally for development, and setting up a demo.

- [Before you begin](#before-you-begin)
- [Install with Docker Compose (PostgreSQL)](#install-with-docker-compose-postgresql)
- [Use SQLite instead of PostgreSQL](#use-sqlite-instead-of-postgresql)
- [Serve over HTTPS behind a reverse proxy](#serve-over-https-behind-a-reverse-proxy)
- [Install LoanServ as an app](#install-loanserv-as-an-app)
- [Local development without Docker](#local-development-without-docker)
- [Demo environment](#demo-environment)

## Before you begin

| Requirement | Notes |
|---|---|
| Docker Engine with **Compose v2.24 or newer** | The compose file marks `.env` as optional (`required: false`), which needs Compose 2.24+. Check with `docker compose version`. |
| A machine that stays on | The nightly jobs (billing, late charges, notices, scheduled statements and backups) run inside the container. |
| Disk space | Grows with uploaded documents, generated statements, TMO attachments and backups. Backups are full copies of a company, so plan for several times the size of your data, or keep them on another disk ([`LOANSERV_BACKUP_DIR`](configuration.md#environment-variables)). |
| Outbound email (SMTP) | Needed for statements, notices, receipts, portal invites, password resets and two-step sign-in codes. LoanServ runs without it, but those emails aren't sent. |

LoanServ runs as a single container (FastAPI on port 8080) plus a PostgreSQL 16 container. PDF generation and TMO imports are the most demanding tasks; everything else is light.

## Install with Docker Compose (PostgreSQL)

This is the recommended install. The published [`docker-compose.yml`](../docker-compose.yml) runs LoanServ with a bundled PostgreSQL database, both stored in Docker volumes.

1. Make a folder and download the compose file:

   ```bash
   mkdir loanserv && cd loanserv
   curl -fsSLO https://raw.githubusercontent.com/mstras/LoanServ/main/docker-compose.yml
   ```

2. Create a `.env` file next to it with at least a new admin password, a database password and your public address. Start from [`.env.example`](../.env.example):

   ```bash
   curl -fsSL -o .env https://raw.githubusercontent.com/mstras/LoanServ/main/.env.example
   ```

   Then edit `.env`. At a minimum set:

   ```ini
   ADMIN_EMAIL=you@yourcompany.com
   ADMIN_PASSWORD=a-long-unique-password
   POSTGRES_PASSWORD=another-long-unique-password
   BASE_URL=https://loans.yourcompany.com
   TZ=America/New_York
   ```

   See [Configuration](configuration.md) for every setting.

   > [!WARNING]
   > `ADMIN_EMAIL` and `ADMIN_PASSWORD` are only used the **first** time LoanServ starts, to create the first super admin. Changing them later has no effect: change the password under **Your account** instead. Set `POSTGRES_PASSWORD` before the first start too. Postgres keeps the password it was created with.

3. Start it:

   ```bash
   docker compose up -d
   ```

4. Open `http://<server>:8080` (or your `LOANSERV_PORT`) and sign in with the admin email and password from `.env`.

**Expected result:** you're signed in to a company called **My Company** (short name `default`). Docker created two volumes:

| Volume | Holds |
|---|---|
| `loanserv-data` (mounted at `/data`) | Company files and uploads, statements, imports, backups, and the generated secret key. |
| `loanserv-db` | The PostgreSQL database: one schema per company (`co_<short-name>`) plus `loanserv_system` for user accounts. |

Next, work through the [first-run checklist](configuration.md#first-run-checklist).

> [!CAUTION]
> If you don't set `SECRET_KEY`, LoanServ generates one on first start and saves it as `/data/.secret_key`. Unless you set `ENCRYPTION_KEY`, that key also encrypts stored bank account and tax ID numbers. **Losing the `loanserv-data` volume loses the key**, and those numbers can't be decrypted again. See [Protect your keys](operations.md#protect-your-keys).

### Health check

The container has a built-in health check that calls `GET /healthz`. `docker compose ps` shows `healthy` once it's up.

## Use SQLite instead of PostgreSQL

SQLite keeps each company in its own database file under `/data/companies/`, with user accounts in `/data/system.db`. It suits a single small office; PostgreSQL handles more simultaneous users better.

To switch, edit `docker-compose.yml` before the first start:

1. Delete the whole `db:` service.
2. In the `loanserv` service, delete the `DATABASE_URL:` line and the `depends_on:` block.
3. Delete `loanserv-db:` under `volumes:` at the bottom.

All data then lives in the `loanserv-data` volume.

> [!NOTE]
> Switching an existing install between SQLite and PostgreSQL doesn't move data. To move a company, back it up on the old setup and restore it as a new company on the new one ([Backups](operations.md#backup-and-restore)). Backups work across both databases.

## Serve over HTTPS behind a reverse proxy

Put LoanServ behind a reverse proxy that terminates TLS. Then:

1. Set the public address and secure cookies in `.env`:

   ```ini
   BASE_URL=https://loans.yourcompany.com
   SECURE_COOKIES=true
   ```

   `BASE_URL` is used in every portal link that LoanServ emails (invites, password resets, statements, notices). `SECURE_COOKIES=true` makes the sign-in cookie HTTPS-only.

2. Restart: `docker compose up -d`.

### Caddy

```caddyfile
loans.yourcompany.com {
    request_body {
        max_size 4GB
    }
    reverse_proxy loanserv:8080
}
```

If Caddy runs outside the compose network, use `reverse_proxy 127.0.0.1:8080` and keep port 8080 bound to localhost (for example `LOANSERV_PORT=127.0.0.1:8080`).

### Nginx

```nginx
server {
    listen 443 ssl http2;
    server_name loans.yourcompany.com;
    # ssl_certificate / ssl_certificate_key ...

    client_max_body_size 4g;      # TMO files (up to 500 MB) and backup uploads (up to 4 GB)
    proxy_read_timeout 300s;      # large uploads and PDF batches

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

### Client IP addresses

The image starts uvicorn with `--proxy-headers` and trusts `X-Forwarded-For` only from localhost and private networks (`FORWARDED_ALLOW_IPS=127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`). Sign-in lockouts and the [activity ledger](user-guide.md#activity-ledger) use that address.

If your proxy reaches LoanServ from a public IP address (a proxy on another network), add its address to `FORWARDED_ALLOW_IPS` in the `environment:` section of the compose file, or the ledger records the proxy's address for every visitor.

> [!TIP]
> Uploading very large TMO files or backups through a proxy can hit size or time limits. Copy them straight into the data volume instead: see [Get the file into LoanServ](tmo-migration.md#1-get-the-file-into-loanserv) and [Upload a backup](operations.md#move-a-company-to-another-server).

## Install LoanServ as an app

LoanServ is a progressive web app (PWA). Installing needs HTTPS, or `localhost`.

| Device | How |
|---|---|
| Chrome or Edge on Windows, macOS or Linux | Open LoanServ and choose **Install** in the address bar (or the browser menu → *Install LoanServ*). |
| iPhone or iPad (Safari) | Tap **Share → Add to Home Screen**. |
| Android (Chrome) | Open the menu and tap **Add to Home screen** or **Install app**. |

Staff get the LoanServ app, with shortcuts to Search, Loans, Requests and New loan when you press and hold (or right-click) its icon. Borrowers and investors who install from their portal get an app that opens their company's portal.

The app never stores pages or account data on the device. Without a connection it shows an offline page.

## Local development without Docker

1. Install **Python 3.12** (the version in the Docker image) and the system libraries:

   | System | Command |
   |---|---|
   | Debian / Ubuntu | `sudo apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 fonts-dejavu-core mdbtools` |
   | macOS (Homebrew) | `brew install pango mdbtools` |

   Pango and HarfBuzz are needed by WeasyPrint to make PDFs. `mdbtools` is only needed to import TMO files.

2. Install the Python packages and test tools:

   ```bash
   python3.12 -m venv .venv && . .venv/bin/activate
   pip install -r requirements.txt pytest httpx
   ```

3. Run the tests:

   ```bash
   pytest -q
   ```

4. Start a development server with its own data folder and the scheduler off:

   ```bash
   DATA_DIR=./data ENABLE_SCHEDULER=false uvicorn app.main:app --reload --port 8080
   ```

   Without `DATABASE_URL` it uses SQLite in `./data`. Sign in with `admin@example.com` / `change-me` (the defaults); you're asked to choose a new password.

## Demo environment

`scripts/seed_demo.py` fills a data folder with fictional loans, borrowers, investors, payments, draws and statements. It's for trying LoanServ out and for the README screenshots. The scripts aren't in the Docker image, so run it from a copy of the repository.

```bash
DATA_DIR=/tmp/demo python scripts/seed_demo.py
DATA_DIR=/tmp/demo python scripts/seed_demo.py "Seaside Bridge Lending"   # optional second company
DATA_DIR=/tmp/demo ENABLE_SCHEDULER=false uvicorn app.main:app --port 8811
```

> [!WARNING]
> **Demo only.** The demo accounts have the password `demo`. Never seed a production data folder.

| Sign in at | Email | Password |
|---|---|---|
| `/login` (staff) | `demo@example.com` | `demo` |
| `/portal/login?c=default` (borrower) | `ap@maple.example` | `demo` |
| `/investor/login?c=default` (investor) | `coastal@example.com` | `demo` |

With the demo running on port 8811, `python scripts/screenshots.py` regenerates the images in `docs/screenshots/` (it needs Playwright and `pdftoppm`).
