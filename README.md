# LoanServ

Self-hosted loan servicing for private lenders: payments, monthly daily-balance billing, statements, draws, multi-investor funding, trust accounting, escrow, 1099s and NACHA ACH files, with a direct importer for The Mortgage Office (.TMO) databases. One Docker container (FastAPI). It stores data in SQLite, or in Postgres if you set `DATABASE_URL`.

![Dashboard](docs/screenshots/dashboard.png)

## Screenshots

| | |
|---|---|
| **Loan overview** — post payments, what's due, loan summary<br>![Loan overview](docs/screenshots/loan-overview.png) | **Monthly daily-balance billing** — bills issued on the average daily balance<br>![Billing](docs/screenshots/billing.png) |
| **Draws** — construction budget, holdback, draw requests<br>![Draws](docs/screenshots/draws.png) | **Investors** — dollar funding, per-investor rates and spread, transfers<br>![Investors](docs/screenshots/investors.png) |
| **NACHA file** — ACH debits with settle, returns and NSF fees<br>![ACH file](docs/screenshots/ach-file.png) | **Trust account** — automatic custodial ledger and reconciliation<br>![Trust account](docs/screenshots/trust.png) |
| **Billing statement PDF** — emailed to borrowers, with remittance coupon<br>![Statement](docs/screenshots/statement.png) | **Borrower portal** — balance, history, statements, ACH payments<br>![Portal](docs/screenshots/portal.png) |
| **Loan list**<br>![Loans](docs/screenshots/loans.png) | **Import from The Mortgage Office**<br>![TMO import](docs/screenshots/import.png) |
| **Investor statements** — batch run, saved and emailed PDFs<br>![Investor statements](docs/screenshots/investor-statements.png) | **Investor statement PDF** — opening/closing position, earnings, payouts, activity<br>![Investor statement](docs/screenshots/investor-statement.png) |
| **Investor portal** — positions, distributions, statements, 1099s<br>![Investor portal](docs/screenshots/investor-portal.png) | |
| **Companies** — separate company files, switch from the sidebar<br>![Companies](docs/screenshots/companies.png) | **Users & access** — one login, a role per company<br>![Users](docs/screenshots/users.png) |

All data in the screenshots is fictional. To recreate the demo: `DATA_DIR=/tmp/demo python scripts/seed_demo.py ["Company name"]`, then sign in as `demo@example.com` / `demo`.

## Features

| Area | What it does |
|---|---|
| **Loans** | Board new originations or existing loans mid-life (current balance, next due, interest paid-to, escrow, suspense). Supports amortizing, interest-only and balloon loans; 30/360, Actual/365 and Actual/360 interest; construction/LOC draws; prepayment penalties. |
| **Payments** | Automatic allocation: installments due (interest → principal → escrow) → late charges → fees. Extra funds go to principal or to suspense, and partial payments go to suspense. Payoffs accrue per-diem interest and apply escrow. Backdated payments and reversals are exact (see *Ledger engine*). |
| **Late charges** | % of P&I (with a minimum) or flat, after a grace period. Assessed nightly, one per missed installment, with an optional emailed past-due notice. Fees can be waived. |
| **Statements** | PDF billing statement with the amount due, past-due breakdown, delinquency notice, YTD totals, activity and a remittance coupon. You can run them for one loan or the whole portfolio, email them as attachments and auto-run them monthly. |
| **ACH / NACHA** | Recurring authorizations (PPD/CCD) and portal one-time debits (WEB). The file generator makes one batch per SEC code and can add an optional balancing offset. Workflow: generate → download → mark uploaded → settle (posts payments) → handle returns (R-codes reverse the payment, charge an NSF fee and deactivate the authorization on fatal codes). Account numbers are Fernet-encrypted at rest. |
| **Escrow** | Tax and insurance items with frequency and next due date, disbursements (can go negative as an advance), and the required monthly amount compared with what's collected. |
| **Investors** | Participations by % per loan. Each payment's P&I is split pro-rata less the servicing-fee strip. Investor statements (PDF/email). Payouts go out as a NACHA **credit** file or are marked paid by check/wire. |
| **Borrower portal** | `/portal`: balance, amount due, payoff estimate, payment history, statement PDFs, and scheduling a one-time ACH payment with an authorization checkbox. Borrowers get access by emailed invite link. |
| **Payoff** | Quote for any date and a payoff letter PDF with per diem. |
| **Reports** | Trial balance, delinquency aging, payment register, Form 1098 data (CSV with TINs for e-filing, plus per-loan year-end interest PDFs), escrow, maturity schedule, audit trail, email log. |
| **Users** | Admin / staff / read-only roles. Every change is written to the audit log. |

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
| **Multi-investor funding** | Each investor owns a dollar amount of a loan at their own rate. Their share floats with draws and paydowns; we keep the spread to the note rate plus late charges and fees. Includes buy-ins, return of capital, investor-to-investor transfers, and draws funded pro rata, by one investor, or by the house. Fixed-percentage participations still work. |
| **Draws** | Commitment and holdback, construction budget line items, draw requests (inspection, % complete, fee) with approve / reject / fund, no over-drawing a line or the commitment, and a portfolio draw queue. |
| **Property & insurance** | Multiple properties per loan. Insurance policies with expiration tracking, an expiring/expired report, and automatic renewal emails to the borrower and agent. |
| **Trust account** | Custodial ledger that records itself as money moves: payments in; draws, escrow, refunds and investor payouts out; investor funding in. Manual entries, cleared/uncleared, and bank-statement reconciliation. |
| **Investor statements & portal** | Statements show each position's beginning and ending funded balance, new funding, draws and transfers, principal returned, interest, servicing fees, net earned, what was paid out and what's still owed, and year-to-date taxable interest. Run them for every investor at once (or automatically each month); they're saved and emailed as PDFs. Investors can sign in at `/investor` to see positions and loan status, distributions, saved statements and their 1099-INT PDFs. |
| **1099-INT** | Interest paid to each investor by check/ACH date, a CSV with TINs for e-filing, and recipient PDFs. Calculated the same way as TMO's 1099 figures, so imported history produces matching amounts. |
| **Notes & documents** | Per-loan notes and file uploads. |

## Importing from The Mortgage Office

A `.TMO` file is a Microsoft Access (Jet 4) database. LoanServ reads it directly with mdbtools, which is included in the image.

1. Get the file into LoanServ: upload it on **Settings → Import from TMO**, or for large files copy it into the data volume:
   `docker compose cp YourCompany.TMO loanserv:/data/imports/`
2. On **Settings → Import from TMO** (or when creating a company: "then import a TMO company file"), pick the file and start. A 400 MB file takes under a minute.
3. Every TMO loan is boarded **frozen** (read-only) at TMO's own balances: principal, unpaid interest, late charges and charges owed. All history comes across as read-only records: borrower payments, monthly billing statements, draws and investor funding/transfers, investor distributions (with check numbers), trust-account entries, old NACHA files, properties, insurance, notes and the attachment index.
4. The importer checks that every loan's history adds up to TMO's principal balance and reports any that don't.
5. Attachments: TMO keeps the PDFs outside the database. Copy its attachment folder to `/data/files/<company short-name>/tmo_attachments/` (e.g. with `docker compose cp`) and re-run the import with "replace" to link them.

Command-line alternative:
`docker compose exec loanserv python -m app.importers.tmo /data/imports/YourCompany.TMO --company <short-name> [--replace]`, or `--create "Company name"` to import into a new company.

## Deploy

Requirements: Docker with Compose v2.24 or newer.

```bash
mkdir loanserv && cd loanserv
curl -fsSLO https://raw.githubusercontent.com/mstras/LoanServ/main/docker-compose.yml
docker compose up -d
```

That's all: Docker creates the `loanserv-data` and `loanserv-db` volumes, and LoanServ creates its folders and a random secret key on first start. Open `http://<server>:8080` and sign in with **admin@example.com / change-me**, then change the password on *Users & access*.

Optional configuration — copy [`.env.example`](.env.example) to `.env` next to `docker-compose.yml` to set the admin login used on first start, the port (`LOANSERV_PORT`), `BASE_URL` for portal links, SMTP for email, and `SECURE_COOKIES=true` when serving over HTTPS behind a reverse proxy. Then fill in **Settings → Company** and **Settings → NACHA** from your bank's ACH origination setup sheet.

Prefer SQLite? Remove the `db` service, the `DATABASE_URL` line and `depends_on` from the compose file; data then lives entirely in the `loanserv-data` volume.

**Backups:** back up both volumes (for example `docker run --rm -v loanserv_loanserv-data:/d -v "$PWD":/b alpine tar czf /b/loanserv-data.tgz -C /d .`, and `pg_dump` for the database). The data volume holds the generated secret key that encrypts stored bank and tax ID numbers — without it they can't be decrypted. To manage the key yourself, set `SECRET_KEY` / `ENCRYPTION_KEY` in `.env`.

The GitHub Actions workflow (`.github/workflows/docker.yml`) runs the tests and publishes `ghcr.io/<owner>/loanserv` images (`latest`, and version tags on releases).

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
