<img src="app/static/icons/mark.svg" width="64" height="64" alt="LoanServ logo">

# LoanServ

Self-hosted loan servicing for private lenders: payments, monthly daily-balance billing, statements, draws, multi-investor funding, trust accounting, escrow, 1099s and NACHA ACH files, with a direct importer for The Mortgage Office (.TMO) databases. One Docker container (FastAPI). It stores data in SQLite, or in Postgres if you set `DATABASE_URL`.

## Documentation

| Guide | For |
|---|---|
| [Documentation home](docs/README.md) | Where to start, by role |
| [Installation](docs/installation.md) | Docker Compose (PostgreSQL or SQLite), HTTPS behind a reverse proxy, installing the app, local development, demo |
| [Configuration](docs/configuration.md) | Every environment variable, the first-run checklist, roles and permissions |
| [User guide](docs/user-guide.md) | Day-to-day servicing: loans, payments, draws, investors, statements, payoffs, ACH, trust, reports, activity ledger |
| [Borrower and investor portals](docs/portals.md) | A guide you can share with borrowers and investors |
| [Migrating from The Mortgage Office](docs/tmo-migration.md) | Importing `.TMO` company files |
| [Operations](docs/operations.md) | Nightly jobs, backups and restores, keys, upgrades, troubleshooting |

![Dashboard](docs/screenshots/dashboard.png)

*Dashboard: portfolio totals, an aging bar you can filter by, what needs attention, and six months of collections.*

## Screenshots

| | |
|---|---|
| **Loan overview** — post payments with quick-fill amounts, what's due, construction progress, investor coverage<br>![Loan overview](docs/screenshots/loan-overview.png) | **Payment review** — how a payment will be applied, and warnings, before anything is posted<br>![Payment review](docs/screenshots/payment-review.png) |
| **Quick search** — Ctrl K (⌘K on a Mac) finds loans, borrowers and investors from anywhere<br>![Quick search](docs/screenshots/quick-search.png) | **Activity ledger** — every change, who made it and when, field by field, with a tamper check<br>![Activity](docs/screenshots/activity.png) |
| **Monthly daily-balance billing** — bills issued on the average daily balance<br>![Billing](docs/screenshots/billing.png) | **Dark mode** — light, dark, or match your device<br>![Dark mode](docs/screenshots/dark-mode.png) |
| **Draws** — construction budget, holdback, draw requests<br>![Draws](docs/screenshots/draws.png) | **Loan investors** — dollar funding, per-investor rates and spread, lock-ups, transfers, ending a participation<br>![Investors](docs/screenshots/investors.png) |
| **Investor distributions** — due now vs. not yet due on each investor's schedule<br>![Distributions](docs/screenshots/distributions.png) | **NACHA file** — investor credit file with deposit notices<br>![ACH file](docs/screenshots/ach-file.png) |
| **Requests** — payoff statements and returns of funds asked for in the portals<br>![Requests](docs/screenshots/requests.png) | **Payoff request** — quote for the requested date, send the letter to the borrower and closing agent<br>![Payoff request](docs/screenshots/payoff-request.png) |
| **Notifications** — mass notices and deposit notices, with delivery history<br>![Notifications](docs/screenshots/notifications.png) | **Deposit notices** — per-investor amounts and delivery status<br>![Deposit notices](docs/screenshots/deposit-notices.png) |
| **Compose** — pick an audience, start from a template, preview before sending<br>![Compose](docs/screenshots/compose.png) | **Email templates** — edit every automatic email, plus custom templates<br>![Email templates](docs/screenshots/email-templates.png) |
| **Template editor** — merge fields and a live preview on sample data<br>![Template editor](docs/screenshots/template-editor.png) | **Trust account** — automatic custodial ledger and reconciliation<br>![Trust account](docs/screenshots/trust.png) |
| **Billing statement PDF** — emailed to borrowers, with remittance coupon<br>![Statement](docs/screenshots/statement.png) | **Payoff letter PDF**<br>![Payoff letter](docs/screenshots/payoff-letter.png) |
| **Borrower portal** — amount due up front, pay, autopay, payoff requests, history and statements<br>![Portal](docs/screenshots/portal.png) | **Borrower portal: requests & bank accounts** — payoff requests, saved accounts, autopay<br>![Portal requests](docs/screenshots/portal-requests.png) |
| **Investor portal** — capital allocation, blended yield, lock-ups, distributions, statements, 1099s<br>![Investor portal](docs/screenshots/investor-portal.png) | **Investor portal: return of funds & deposit account**<br>![Investor portal funds](docs/screenshots/investor-portal-funds.png) |
| **Investor statements** — batch run, saved and emailed PDFs<br>![Investor statements](docs/screenshots/investor-statements.png) | **Investor statement PDF** — opening/closing position, earnings, payouts, activity<br>![Investor statement](docs/screenshots/investor-statement.png) |
| **Loan list**<br>![Loans](docs/screenshots/loans.png) | **Settings** — logo, company details, automation<br>![Settings](docs/screenshots/settings.png) |
| **Import from The Mortgage Office** (Settings tab)<br>![TMO import](docs/screenshots/import.png) | **Companies** — separate company files, switch from the sidebar<br>![Companies](docs/screenshots/companies.png) |
| **Users & access** — one sign-in, a role per company<br>![Users](docs/screenshots/users.png) | **Borrowers** — portal status, bulk invites, names to review<br>![Borrowers](docs/screenshots/borrowers.png) |
| **Borrower record** — individual or business, contact person, state dropdowns, portal access<br>![Borrower](docs/screenshots/borrower-form.png) | **Portal sign-in** — forgot password, optional emailed sign-in codes<br>![Portal sign-in](docs/screenshots/portal-signin.png) |
| **Backups** — back up now, schedule, download, upload and restore<br>![Backups](docs/screenshots/backups.png) | **Loan documents** — upload several at once, sorted by type, shared to portals<br>![Loan documents](docs/screenshots/loan-documents.png) |
| **On a phone** — lists become cards; a slim header with search and a full-screen menu<br><img src="docs/screenshots/phone-loans.png" width="300" alt="Loans on a phone"> | **A loan on a phone** — everything stacks into one column; works as an installed app<br><img src="docs/screenshots/phone-loan.png" width="300" alt="A loan on a phone"> |

All data in the screenshots is fictional. To recreate the demo: `DATA_DIR=/tmp/demo python scripts/seed_demo.py ["Company name"]`, then sign in as `demo@example.com` / `demo` (borrower portal `ap@maple.example` / `demo`, investor portal `coastal@example.com` / `demo`). `scripts/screenshots.py` regenerates these images from a running demo.

## Features

| Area | What it does |
|---|---|
| **Activity ledger** | Every change in a company — each record created, edited or deleted, field by field — with who made it (staff, borrower, investor or the system), the time to the second, IP address and device. Entries are hash-chained so any later change to the history is detected (*Verify the ledger*); passwords and bank or tax numbers are never written. Filter by person, loan, record or date, see a single record's history, and export to CSV. |
| **Everyday use** | Search across loans, borrowers and investors (press <kbd>/</kbd>). Lists page and sort by any column, and show as cards on phones. Payments are previewed before they're posted. Form errors appear next to the field, with your entries kept. Light, dark or automatic theme. Works as an installed app on phones, tablets and desktops, with app shortcuts. |
| **Loan documents** | A Documents tab on every loan: drag in several files at once, sorted by type (note, deed of trust, title, appraisal, insurance, closing statement, draws and more — detected from the file name or chosen), view PDFs and images in the browser, rename, retype or delete. Share chosen documents with the borrower and/or the loan's investors in their portals (optionally emailing them that it's ready), and save payoff statements straight to the loan. Included in backups. |
| **Loans** | Board new originations or existing loans mid-life (current balance, next due, interest paid-to, escrow, suspense). Supports amortizing, interest-only and balloon loans; 30/360, Actual/365 and Actual/360 interest; construction/LOC draws; prepayment penalties. |
| **Payments** | Automatic allocation: installments due (interest → principal → escrow) → late charges → fees. Extra funds go to principal or to suspense, and partial payments go to suspense. Payoffs accrue per-diem interest and apply escrow. Backdated payments and reversals are exact (see *Ledger engine*). |
| **Late charges** | % of P&I (with a minimum) or flat, after a grace period. Assessed nightly, one per missed installment, with an optional emailed past-due notice. Fees can be waived. |
| **Statements** | PDF billing statement with the amount due, past-due breakdown, delinquency notice, YTD totals, activity and a remittance coupon. You can run them for one loan or the whole portfolio, email them as attachments and auto-run them monthly. Print a whole run as one PDF (all, or only those not emailed) for mailing paper copies. |
| **ACH / NACHA** | Recurring authorizations (PPD/CCD) and portal one-time debits (WEB). The file generator makes one batch per SEC code and can add an optional balancing offset. Workflow: generate → download → mark uploaded → settle (posts payments) → handle returns (R-codes reverse the payment, charge an NSF fee and deactivate the authorization on fatal codes). Account numbers are Fernet-encrypted at rest. |
| **Escrow** | Tax and insurance items with frequency and next due date, disbursements (can go negative as an advance), and the required monthly amount compared with what's collected. |
| **Investors** | Dollar or percentage participations per loan, each at the investor's own rate. Every posted payment is split automatically: principal by share, interest scaled from the note rate to the investor's rate (the difference is your spread). Payouts go out as a NACHA **credit** file or are marked paid by check/wire, on each investor's distribution schedule. |
| **Borrower portal** | `/portal`: balance, amount due, payoff estimate, notices, payment history, statement PDFs, one-time ACH payments, saved bank accounts and automatic monthly payments, and payoff statement requests. Borrowers get access by emailed invite link. |
| **Payoff** | Quote for any date and a payoff demand statement PDF: itemized payoff, standard and one-off payoff charges, per diem until the statement expires, late-charge warning, how the payoff is applied, property list, and your own conditions, wire instructions and disclosures (Settings → Payoff statements). |
| **Reports** | Trial balance, delinquency aging, payment register, Form 1098 data (CSV with TINs for e-filing, plus per-loan year-end interest PDFs), escrow, maturity schedule, audit trail, email log. |
| **Notifications** | Email borrowers or investors in bulk — all active, delinquent, maturing soon, on chosen loans, or picked by name — with merge fields, attachments, preview and per-recipient delivery status and retry. Every message also appears in the recipient's portal. **Deposit notices** go to investors with each ACH credit file (distributions and returns of capital) and with check/wire payments. |
| **Email templates** | Every automatic email (statements, receipts, reminders, past-due and returned-payment notices, insurance renewals, portal invites, deposit notices, payoff letters, request acknowledgements and more) can be edited with a live preview and a test send, and restored to the default. Custom templates for anything else. A broken edit falls back to the built-in wording, so automation never stops. |
| **Requests** | Borrowers request a payoff statement from the portal (date, reason, optional title company / closing agent); investors request a return of funds (full or partial, one loan or all, ACH/check/wire). Staff work them from **Requests**: send the payoff letter, return the funds, or decline with a reason. |
| **Bank accounts** | Borrowers add and remove bank accounts and sign up for autopay in the portal. Investors change their deposit account (password required); by default the change is held until staff approve it, and every change is emailed to the account holder and the company. |
| **Borrowers & investors** | Each is an individual (first / middle / last / suffix) or a business, trust or IRA (legal name, entity type, state of formation, and a contact person with title). Mobile and main phone, US state dropdowns, email and ZIP checks. Older records and TMO imports are split into these fields automatically; a "Names to review" filter lists any that need a look. |
| **Portal sign-in** | Invites by email (or in bulk from the Borrowers / Investors lists, or from a loan's page); invite links expire in 7 days. "Forgot password" emails a 1-hour reset link. One email can reach several records — an owner with several LLCs picks which to view and can switch. Repeated failed sign-ins lock out for 15 minutes (staff sign-in too). Optional two-step sign-in with emailed codes and "remember this device for 30 days" (on by default for investors). Staff never see or set portal passwords; removing access signs the person out immediately. |
| **Staff sign-in** | Passwords of at least 12 characters, with common ones refused. Two-factor sign-in with any authenticator app, with 10 one-time recovery codes; a super admin can require it for all staff on *Users & access*. Sessions end after an hour without activity or 12 hours in any case (both adjustable), and *Your account* shows where you're signed in and signs you out everywhere. Bank and ACH settings, NACHA files, 1098/1099 exports, user changes and restoring a backup ask for the password (and code) again if it wasn't typed in the last 10 minutes. Sign-ins, failed sign-ins and these actions are in the activity ledger. |
| **Branding** | Upload a logo per company (plus an optional version for the dark sidebar). It's shown in the sidebar, the portals, sign-in pages and on statements, letters and tax forms. |
| **Users** | Admin / staff / read-only roles. Every change is written to the audit log. |
| **Backups** | Back up a company from *Settings → Backups* — data and files in one .zip — or on a schedule (daily, weekly or monthly, keeping the last N). Download backups, upload them, and restore either over the company (its current data is saved first) or as a new company, e.g. to move to another server. Optional password protection (AES-256) for every new backup. Backups work across SQLite and Postgres. |
| **Install as an app** | Progressive web app on desktop, iPhone/iPad and Android: staff install LoanServ, and borrowers and investors install an app that opens their company's portal. Nothing private is stored on the device. See *Deploy*. |
| **Time zone** | Each company picks how times are shown (default US Eastern). TMO timestamps are imported as local time. |
| **Update notice** | "Update available" appears in the sidebar, above the version number, when a newer release is published here (checked every 6 hours; can be turned off). |
| **Security** | Bank and tax ID numbers encrypted at rest. Staff and portal sign-in lockouts, optional two-step portal sign-in, expiring invite and reset links. Each company's data, uploads and import files are kept apart. Upload size limits, CSV exports protected against spreadsheet formulas, read-only users can't export, and 1098/1099 exports are audited. The database enforces links between records, and money is stored as whole cents in 64-bit columns. |

## Multiple companies and users

LoanServ works like TMO's company databases: each **company** is a separate company file with its own loans, borrowers, investors, settings, trust account, ACH setup and nightly jobs.

- **Switching:** pick the company from the selector at the top of the sidebar. Every screen, report, statement and ACH file applies to the current company.
- **Storage:** SQLite (the default) keeps one database file per company in `/data/companies/`. Postgres keeps one schema per company (`co_<short-name>`) plus `loanserv_system` for accounts.
- **Users:** one login per person, with a role in each company: **admin** (settings, users, imports), **staff** (day-to-day servicing) or **read-only** (no changes). **Super admins** create companies and manage everyone on *Companies* and *Users & access*. Company admins can add people to their own company from *Settings*.
- **Borrower portal:** links carry the company (`/portal?c=short-name`), and invitation, statement and reminder emails add it automatically.
- **TMO imports:** create a company and choose "then import a TMO company file", or run `python -m app.importers.tmo FILE --create "Company name"`.
- **Database upgrades:** new columns are added automatically on start.
- **Upgrading from 1.0.x:** the existing database becomes the first company on first start, keeping its name from Settings, and existing users keep their access. Admins become super admins.

## Private-lending features

| Area | What it does |
|---|---|
| **Monthly average-daily-balance billing** | For interest-only, line-of-credit and construction loans (`Billing = adb`). Each night it closes every finished calendar month: interest on the average daily balance (Actual/360 or Actual/365), billed and due on the loan's due day the next month. Payments apply to the oldest bill first, then late charges and fees; extra goes to principal once every bill is paid. Late charges are a % of the bill. Payoffs include interest accrued since the last bill. |
| **Multi-investor funding** | Each investor owns a dollar amount of a loan at their own rate. Their share floats with draws and paydowns; we keep the spread to the note rate plus late charges and fees. Includes buy-ins, return of capital (paid by ACH, check or wire), investor-to-investor transfers, and draws funded pro rata, by one investor, or by the house. Fixed-percentage participations still work. |
| **Distribution schedules** | Pay investors daily, weekly, semi-monthly, monthly, quarterly, semi-annually or annually — a company default plus a per-investor choice. Distributions are calculated as payments post and become payable once their period closes; the Distributions page shows what's due now, what's held and when it becomes payable, with a per-investor "pay now" override. |
| **Late charges to investors** | Optional: pass a percentage of late charges collected through to a loan's investors (by their share), from a chosen date forward, so past distributions are never rewritten. Shown as "Late charges & other" and included in 1099-INT income. |
| **Lock-up periods** | Set when an investor joins a loan (months or a date) and editable later. Until it ends the investor can't request those funds back in the portal; staff can still return capital early. |
| **Draws** | Commitment and holdback, construction budget line items, draw requests (inspection, % complete, fee) with approve / reject / fund, no over-drawing a line or the commitment, and a portfolio draw queue. |
| **Property & insurance** | Multiple properties per loan. Insurance policies with expiration tracking, an expiring/expired report, and automatic renewal emails to the borrower and agent. |
| **Trust account** | Custodial ledger that records itself as money moves: payments in; draws, escrow, refunds and investor payouts out; investor funding in. Manual entries, cleared/uncleared, and bank-statement reconciliation. |
| **Investor statements & portal** | Statements show each position's beginning and ending funded balance, new funding, draws and transfers, principal returned, interest, servicing fees, net earned, what was paid out and what's still owed, and year-to-date taxable interest. Run them for every investor at once (or automatically each month); they're saved and emailed as PDFs. Investors can sign in at `/investor` to see positions and loan status, distributions, saved statements and their 1099-INT PDFs. |
| **1099-INT** | Interest paid to each investor by check/ACH date, a CSV with TINs for e-filing, and recipient PDFs. Calculated the same way as TMO's 1099 figures, so imported history produces matching amounts. |
| **Notes & documents** | Per-loan notes and file uploads. |

## Importing from The Mortgage Office

A `.TMO` file is a Microsoft Access (Jet 4) database. LoanServ reads it directly with mdbtools, which is included in the image.

1. Get the file into LoanServ: upload it on **Settings → Import from TMO**, or for large files copy it into the data volume:
   `docker compose cp YourCompany.TMO loanserv:/data/files/<company short-name>/imports/`
   (each company has its own imports folder, so one company's users never see another company's files; the import page shows the exact path)
2. On **Settings → Import from TMO** (or when creating a company: "then import a TMO company file"), pick the file and start. A 400 MB file takes under a minute.
3. Every TMO loan is boarded **frozen** (read-only) at TMO's own balances: principal, unpaid interest, late charges and charges owed. All history comes across as read-only records: borrower payments, monthly billing statements, draws and investor funding/transfers, investor distributions (with check numbers), trust-account entries, old NACHA files, properties, insurance, notes and the attachment index.
4. The importer checks that every loan's history adds up to TMO's principal balance and reports any that don't.
5. Attachments: TMO keeps the PDFs outside the database. Copy its attachment folder to `/data/files/<company short-name>/tmo_attachments/` (e.g. with `docker compose cp`) and re-run the import with "replace" to link them.

Command-line alternative:
`docker compose exec loanserv python -m app.importers.tmo /data/files/<short-name>/imports/YourCompany.TMO --company <short-name> [--replace]`, or `--create "Company name"` to import into a new company.

## Deploy

Requirements: Docker with Compose v2.24 or newer.

```bash
mkdir loanserv && cd loanserv
curl -fsSLO https://raw.githubusercontent.com/mstras/LoanServ/main/docker-compose.yml
docker compose up -d
```

That's all: Docker creates the `loanserv-data` and `loanserv-db` volumes, and LoanServ creates its folders and a random secret key on first start. Open `http://<server>:8080` and sign in with **admin@example.com / change-me**, where you'll choose a new password. Then turn on two-factor sign-in under *Your account* (your email address at the bottom of the sidebar).

Optional configuration — copy [`.env.example`](.env.example) to `.env` next to `docker-compose.yml` to set the admin login used on first start, the port (`LOANSERV_PORT`), the time zone (`TZ`, default `America/New_York` — business dates and the nightly jobs follow it; each company can also choose how times are shown in Settings), `BASE_URL` for portal links, SMTP for email, `SECURE_COOKIES=true` when serving over HTTPS behind a reverse proxy, and `LOANSERV_UPDATE_CHECK=false` to stop the sidebar from checking GitHub for new releases. Then fill in **Settings → Company** and **Settings → NACHA** from your bank's ACH origination setup sheet.

Prefer SQLite? Remove the `db` service, the `DATABASE_URL` line and `depends_on` from the compose file; data then lives entirely in the `loanserv-data` volume.

**Locked out?** An administrator can set a new password or reset two-factor sign-in on *Users & access*. If nobody can sign in, do it on the server:

```bash
docker compose exec loanserv python -m app.staff reset-2fa you@example.com
docker compose exec loanserv python -m app.staff reset-password you@example.com
```

**Install as an app:** LoanServ is a progressive web app. In Chrome or Edge use *Install* in the address bar; on iPhone or iPad use *Share → Add to Home Screen*; on Android use *Add to Home screen*. Staff get the LoanServ app; borrowers and investors who install from their portal get an app that opens their company's portal. Installing needs HTTPS (or `localhost`). Pages and account data are never stored on the device: without a connection the app shows an "offline" page.

**Backups:** each company can be backed up from *Settings → Backups*, by hand or on a schedule; set `LOANSERV_BACKUP_DIR` to keep them on another disk or a NAS, and turn on password protection if copies leave the server (keep that password safe: a protected backup can't be restored without it). Those backups don't include user accounts or the server's encryption key, so for a whole-server backup also back up both volumes (for example `docker run --rm -v loanserv_loanserv-data:/d -v "$PWD":/b alpine tar czf /b/loanserv-data.tgz -C /d .`, and `pg_dump` for the database). The data volume holds the generated secret key that encrypts stored bank and tax ID numbers — without it they can't be decrypted. To manage the key yourself, set `SECRET_KEY` / `ENCRYPTION_KEY` in `.env`.

The GitHub Actions workflow (`.github/workflows/docker.yml`) runs the tests and checks dependencies for known vulnerabilities (`pip-audit`) on every push, and publishes `ghcr.io/<owner>/loanserv` images only from `main` (`latest`) and release tags (version tags).

## Ledger engine

A loan's balances are never edited directly. They are always derived by replaying the boarding snapshot plus every non-reversed transaction in effective-date order (`app/services/servicing.py → rebuild`). So a backdated payment, an NSF reversal or a rate correction re-allocates everything after it correctly. Investor distributions are reconciled as deltas, so money already paid out is never silently rewritten: a reversal creates offsetting rows.

## Compliance notes

- **ACH:** keep signed PPD/CCD authorizations on file. Portal debits are WEB entries, and NACHA requires a commercially reasonable fraud-detection / account-validation step for first use of a new account. Confirm your ODFI's file requirements (balanced vs. unbalanced, CRLF) before going live, and send them a test file first.
- **1098:** the app produces the data and borrower statements, not official IRS forms. File through IRIS/FIRE or a 1098 e-filing service. A 1098 is generally required only for interest from individuals on loans secured by real property.
- Consumer-purpose mortgages carry additional RESPA/Reg Z servicing rules (periodic statement content, escrow analysis, ARM notices) that this app does not fully implement. It is aimed at business-purpose lending.

## Development

```bash
pip install -r requirements.txt pytest httpx
pytest -q
DATA_DIR=./data ENABLE_SCHEDULER=false uvicorn app.main:app --reload --port 8080
```

## License

Copyright © 2026 Michael Strasser. All rights reserved. The source code is published for viewing only: it may not be used, copied, modified, hosted or redistributed without written permission. See [LICENSE](LICENSE).
