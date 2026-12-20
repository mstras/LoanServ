# Configuration

LoanServ has two layers of configuration:

- **Environment variables** apply to the whole server. Set them in `.env` next to `docker-compose.yml` and restart (`docker compose up -d`).
- **Settings** in the app apply to one company. Admins change them on the **Settings** page.

- [Environment variables](#environment-variables)
- [First-run checklist](#first-run-checklist)
- [Settings reference](#settings-reference)
- [Companies, users and roles](#companies-users-and-roles)

## Environment variables

All of these are optional. LoanServ starts with the defaults shown.

### Server and database

| Variable | Default | Description |
|---|---|---|
| `LOANSERV_PORT` | `8080` | Port on the host (compose only). Use `127.0.0.1:8080` to listen on localhost only, behind a reverse proxy. |
| `TZ` | `America/New_York` | Server time zone. The nightly jobs run at `DAILY_JOB_HOUR` in this zone, and companies that don't choose their own time zone show times in it. |
| `DATABASE_URL` | SQLite (compose sets PostgreSQL) | `postgresql+psycopg://user:pass@host:5432/db` for PostgreSQL. Anything starting with `sqlite`, or unset, uses SQLite files in `DATA_DIR`. The bundled compose file sets this for you. |
| `POSTGRES_PASSWORD` | `loanserv` | Password for the bundled PostgreSQL container (compose only). Set it **before the first start**; the database keeps the password it was created with. The database isn't exposed outside Docker. |
| `DATA_DIR` | `/data` | Where company files, uploads, statements, imports, backups and the generated secret key are kept. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16` (set in the image) | Proxies whose `X-Forwarded-For` header is trusted. Add your proxy's address if it isn't on a private network. See [Client IP addresses](installation.md#client-ip-addresses). |

### Security

| Variable | Default | Description |
|---|---|---|
| `SECRET_KEY` | Generated on first start and saved as `DATA_DIR/.secret_key` | Signs sign-in cookies. If `ENCRYPTION_KEY` is unset, it also produces the key that encrypts bank account and tax ID numbers. |
| `ENCRYPTION_KEY` | Derived from `SECRET_KEY` | Fernet key that encrypts bank account and tax ID numbers at rest. Must be a Fernet key: generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |
| `SECURE_COOKIES` | `false` | Set to `true` when LoanServ is served over HTTPS. The sign-in cookie is then only sent over HTTPS. |
| `SESSION_IDLE_MINUTES` | `60` | Staff are signed out after this many minutes without activity. |
| `SESSION_MAX_HOURS` | `12` | Staff sign in again after this many hours, active or not. |
| `CONFIRM_MINUTES` | `10` | How long a "Confirm it's you" lasts before [sensitive actions](#confirm-its-you) ask for the password again. |
| `ADMIN_EMAIL` | `admin@example.com` | Email of the first super admin. **Used only on the first start**, when no user exists yet. |
| `ADMIN_PASSWORD` | `change-me` | Password of the first super admin. **Used only on the first start.** The log prints a security warning if the default is used. You choose a new password the first time you sign in. |

> [!CAUTION]
> **Don't change or lose `SECRET_KEY` or `ENCRYPTION_KEY` once data exists.** If `ENCRYPTION_KEY` is unset, changing `SECRET_KEY` also changes the encryption key, and every stored bank account and tax ID number becomes unreadable. Everyone is also signed out. Keep a copy of both values (or of `/data/.secret_key`) somewhere safe, apart from your backups. See [Protect your keys](operations.md#protect-your-keys).

### Email (SMTP)

Email is sent only when both `SMTP_HOST` and `SMTP_FROM` are set. Until then, messages are recorded in the email log as "skipped".

| Variable | Default | Description |
|---|---|---|
| `SMTP_HOST` | (none) | Mail server host name. |
| `SMTP_PORT` | `587` | Mail server port. |
| `SMTP_USER` | (none) | User name. Leave blank if the server doesn't need a login. |
| `SMTP_PASSWORD` | (none) | Password or app password. |
| `SMTP_FROM` | (none) | Sender, for example `Your Company <servicing@yourcompany.com>`. |
| `SMTP_STARTTLS` | `true` | Upgrade the connection with STARTTLS (port 587). |
| `SMTP_SSL` | `false` | Use implicit TLS instead (usually port 465). When `true`, STARTTLS isn't used. |

### Jobs, backups and updates

| Variable | Default | Description |
|---|---|---|
| `ENABLE_SCHEDULER` | `true` | Runs the nightly jobs and scheduled backups. Set `false` on a development or second server so two servers don't send the same emails. |
| `DAILY_JOB_HOUR` | `2` | Hour (0–23, server `TZ`) when the nightly job runs. It starts at 5 minutes past the hour. |
| `LOANSERV_BACKUP_DIR` | `DATA_DIR/backups` | Where company backups are written, one folder per company. Point it at a mounted disk or NAS share to keep backups off the server. |
| `MAX_BACKUP_UPLOAD_MB` | `4096` | Largest backup that can be uploaded on *Settings → Backups*. |
| `MAX_BACKUP_UNPACKED_GB` | `50` | Largest total size a backup may unpack to during a restore. A safety limit against damaged or malicious files. |
| `LOANSERV_UPDATE_CHECK` | `true` | Checks GitHub every 6 hours and shows "Update available" in the sidebar. Set `false` on servers without internet access. |
| `LOANSERV_UPDATE_REPO` | `mstras/LoanServ` | GitHub repository checked for new releases. Only GitHub links are ever shown. |

## First-run checklist

Do these in order after the first sign-in. Unless noted, each is on the **Settings** page, which applies to the company selected at the top of the sidebar and is available to admins.

1. **Secure your account.** At the first sign-in you choose a new password (at least 12 characters). Then open **Your account** (your email address at the bottom of the sidebar) and turn on two-factor sign-in. To require it for everyone, see [Staff sign-in](#staff-sign-in).

2. **Rename the first company, or create your companies.** LoanServ starts with one company called **My Company** (short name `default`). Rename it on *Settings → Company & logo* (**Company name**). Create more on **Companies** (see [Companies](#companies)).

3. **Company details and logo.** On *Settings → Company & logo*, fill in **Company name**, **Phone**, **Email**, **Company address**, **Remit payments to** (if different), an optional **License / registration line** and **Office hours**, the **Statement message**, and the **Returned payment (NSF) fee** (default $25.00). Upload a **Logo** (and optionally a light version for the dark sidebar). The logo appears in the sidebar, portals, sign-in pages and on every PDF.

4. **Time zone.** On *Settings → Automation & portals*, choose **Time zone for dates and times**. It controls how times are shown (notifications, requests, the activity ledger, emails and PDFs) and which day counts as "today" for the nightly job. The default is the server's `TZ`.

5. **Email.** Set the `SMTP_*` variables in `.env` and restart. *Settings → Email* then shows "Sending as … via …". To check it, open any template on **Email templates** and choose **Send me a test**.

6. **NACHA / ACH origination.** If you'll collect or pay by ACH, fill in *Settings → Payments & ACH* from your bank's ACH origination setup sheet:

   | Field | What it is |
   |---|---|
   | **Immediate destination (ODFI routing)** | Your bank's routing number. |
   | **Destination name (bank)** | Your bank's name, as it should appear in the file header. |
   | **Immediate origin** | Usually your company ID or tax ID, as your bank specifies. |
   | **Origin name** | Your company's name for the file header. |
   | **Company name (16)** | Name on the batch (16 characters). |
   | **Company ID (10)** | The company ID your bank assigned (10 characters). |
   | **Debit entry description (10)** / **Credit entry description (10)** | Text on the borrower's or investor's bank statement. |
   | **Offset routing** / **Offset account** / **Offset account type** | Only if your bank wants balanced files with an offsetting entry. |

   > [!IMPORTANT]
   > Before going live, confirm with your bank whether they want balanced or unbalanced files, and send them a test file. Keep signed PPD/CCD authorizations on file for every recurring draft.

7. **Payoff statements.** On *Settings → Payoff statements*, set the **Title**, how many days a statement stays valid (**Expires after**), **Make funds payable to**, standard **Charges added to every payoff** (one per line: `Description | amount`), **Signed by**, **Wire instructions**, numbered **Conditions** and an optional **Disclosures page**.

8. **Automation and portals.** On *Settings → Automation & portals*, choose what runs by itself:

   | Setting | Default |
   |---|---|
   | Automatically generate and email statements each month, **on day of month** | Off (day 15) |
   | Email payment reminders, **days before due** | On (5 days) |
   | Email a past-due notice when a late charge is assessed | On |
   | Email receipts for ACH payments | On |
   | Email borrower + agent when an insurance policy is about to expire, **days before expiration** | On (30 days) |
   | Borrower portal enabled (`/portal`) | On |
   | Borrowers can schedule one-time ACH payments in the portal (WEB entries) | On |
   | Borrowers can save and remove their own bank accounts in the portal | On |
   | Borrowers can sign up for automatic monthly payments in the portal | On |
   | Borrower portal: two-step sign-in | Off |
   | Investor portal enabled (`/investor`) | On |
   | Investor portal: two-step sign-in | On |
   | Automatically generate and email last month's investor statements, **on day of month** | Off (day 5) |
   | **Default investor distribution schedule** | Monthly |
   | **Investor deposit notices** | Email when the credit file is marked uploaded to the bank |
   | **Default investor lock-up (months)** | 0 (any time) |
   | **Investors changing their deposit account in the portal** | Allowed, held until staff approve |

   ![Automation & portals settings](screenshots/settings-automation.png)

   Two-step sign-in needs email (SMTP); until it's set up, portals sign in with a password only.

9. **Investors and late charges.** On *Settings → Investors*, optionally pass a share of late charges collected through to investors (**New share (%)**, **For payments dated on or after**). Earlier distributions are never rewritten.

10. **Email templates.** Review the automatic emails on **Email templates** (admins can edit; everyone else can view). Each has a live preview and can be restored to the default.

11. **People.** Add your team on *Settings → People* with a role in this company (see [Roles](#roles-and-permissions)).

12. **Backups.** On *Settings → Backups*, set a schedule and consider a backup password. See [Backup and restore](operations.md#backup-and-restore).

13. **Trust account.** On **Trust account**, create the custodial account so payments, draws and payouts post to it automatically.

## Settings reference

The **Settings** page has these sections (admins only):

| Section | Contains |
|---|---|
| **Company & logo** | Logo (and dark-sidebar version), company name and contact details, remit-to address, license line, office hours, statement message, NSF fee. |
| **Payoff statements** | Title, validity, payable-to, standard charges, signer, wire instructions, conditions, disclosures page. |
| **Payments & ACH** | NACHA / ACH origination fields. |
| **Automation & portals** | Automatic statements, reminders, notices and receipts; insurance renewals; borrower and investor portal switches and two-step sign-in; time zone; distribution schedule; deposit notices; default lock-up; investor bank changes; automatic investor statements. Also **Run nightly job now**. |
| **Investors** | Share of late charges passed through to investors, by date. |
| **Email** | Shows the SMTP sender and host (set by environment variables). |
| **People** | Who can open this company and with which role. |
| **Backups** | Back up now, schedule, password protection, upload, download, restore. |
| **Import from TMO** | Import a `.TMO` company file. See [Migrating from TMO](tmo-migration.md). |

## Companies, users and roles

### Companies

Each **company** is a separate company file, like a company database in TMO, with its own loans, borrowers, investors, settings, trust account, ACH setup and nightly job. Only user accounts are shared.

- Pick the company from the selector at the top of the sidebar. Every screen, report, statement and ACH file applies to the current company.
- Super admins create companies on **Companies**: enter the **Company name**, then choose **Start empty, then go to its settings** or **Then import a TMO company file into it**. Each company gets a short name (used in portal links like `/portal?c=short-name`).
- With SQLite, each company is a file in `/data/companies/`. With PostgreSQL, each company is a schema named `co_<short-name>`.

![Companies](screenshots/companies.png)

### Roles and permissions

Every user has one account and a role in each company they can open. Super admins can open every company as an admin.

| What | Super admin | Admin | Staff | Read-only |
|---|:---:|:---:|:---:|:---:|
| View loans, borrowers, investors, reports | ✓ | ✓ | ✓ | ✓ |
| Post payments, board and edit loans, draws, escrow, investors, notes and documents | ✓ | ✓ | ✓ | |
| Build, download, upload and settle NACHA files | ✓ | ✓ | ✓ | |
| Run statements, send notifications, work requests | ✓ | ✓ | ✓ | |
| Export 1098 and 1099-INT CSV files (with tax ID numbers) | ✓ | ✓ | ✓ | |
| Export other report CSVs, view and print PDFs | ✓ | ✓ | ✓ | ✓ |
| Edit email templates | ✓ | ✓ | view only | view only |
| Settings (all sections), backups, TMO import, **Run nightly job now** | ✓ | ✓ | | |
| Add people to the company and set their role (*Settings → People*) | ✓ | ✓ | | |
| **Activity** ledger and **History** buttons | ✓ | ✓ | | |
| Create and edit companies (**Companies**) | ✓ | | | |
| Manage every user and super admins (**Users & access**) | ✓ | | | |

Read-only users can't save anything: every change is refused.

A company admin can't change a super admin's role, and can't remove themselves. Removing someone from a company takes effect on their next click.

### Staff sign-in

Staff sign in at `/login` with their email and password. Borrower and investor portals have their own sign-in (see [Portals](portals.md#signing-in)).

**Passwords** need at least 12 characters. Common passwords, and ones containing the person's email address, are refused. The first admin account, and any account still using the `ADMIN_PASSWORD` value or the default `change-me`, must choose a new password at the next sign-in.

**Your account** (your email address at the bottom of the sidebar) is where each person:

- changes their password (**Change password**), which signs them out on their other devices;
- turns two-factor sign-in on or off, and gets **New recovery codes**;
- sees **Where you're signed in** (device, IP address, when signed in, last active) and can **Sign out everywhere**.

![Your account](screenshots/account.png)

**Two-factor sign-in** adds a 6-digit code from an authenticator app (such as Google Authenticator, Microsoft Authenticator or 1Password) after the password. To set it up, choose **Set it up** under *Your account*, scan the QR code (or type the key), enter the code and choose **Turn on**. You then get 10 one-time recovery codes, shown only once. Each signs you in once if you lose your phone.

- **Require two-factor for all staff** (super admins, on **Users & access**): anyone without it sets it up the next time they sign in, and nobody can turn it off.
- **Reset two-factor** for someone who lost their phone and recovery codes: super admins on **Users & access**, or company admins on *Settings → People* for people who belong only to their company. They can then sign in with their password and set it up again.
- **Ask for a new password at the next sign-in**: a super admin edits the user on **Users & access**.

**Sessions** end after 60 minutes without activity and after 12 hours in any case (`SESSION_IDLE_MINUTES`, `SESSION_MAX_HOURS`). Signing out ends the session on the server.

#### Confirm it's you

These actions ask for your password (and two-factor code, if it's on) again if you haven't typed it in the last 10 minutes (`CONFIRM_MINUTES`):

- changing the company's ACH settings or an investor's deposit account;
- making or downloading a NACHA file;
- downloading 1098 or 1099 files;
- changing users;
- restoring a backup.

What you filled in is kept, and the action continues once you choose **Continue**.

Sign-ins, failed sign-ins, password and two-factor changes and user changes are recorded in the [activity ledger](user-guide.md#activity-ledger) of every company the person belongs to.

![Users & access](screenshots/users.png)
