# Changelog

## Unreleased

**Borrowers & investors**
- Individual or business: first, middle, last name and suffix for people; legal name, entity type, state of formation and a contact person (with title) for LLCs, trusts and IRAs
- Separate mobile number, second address line for investors, US state dropdowns everywhere, email and ZIP validation
- Existing records and TMO imports are split into the new fields automatically (TMO first/middle/last and contact names are used)
- New merge fields: first_name, last_name, contact_name

## v1.3.0 — 2026-12-10

**Notifications & email templates**
- Mass notices to borrowers or investors with audience filters, merge fields, attachments, preview, delivery status and retry; shown in the portals
- Investor deposit notices with ACH credit files (distributions and returns of capital) and check/wire payments; timing set in Settings
- Every automatic email is an editable template with live preview, test send and reset; custom templates for anything else

**Requests**
- Borrower payoff statement requests and investor return-of-funds requests from the portals, worked from a new Requests page with an open-count badge
- Payoff letter emailed to the borrower and an optional closing agent; returns of capital by ACH (queued for the next credit file), check or wire

**Investors**
- Distribution schedules: daily, weekly, semi-monthly, monthly, quarterly, semi-annual or annual, per investor with a company default
- Lock-up periods per position before an investor may request a return of funds
- Returns of capital can be paid by ACH

**Portals**
- Borrowers save bank accounts and sign up for autopay; investors change their deposit account, held for staff approval by default
- Notices, request history and payoff letter downloads

**Interface**
- Sidebar regrouped into sections with icons; Import from TMO moved into Settings
- Company logo upload, shown in the sidebar, portals, sign-in pages and PDFs
- "Send email" from borrower and investor pages

## v1.2.0 — 2026-12-09

**Investor statements**
- New statement layout: beginning and ending funded balance per position, new funding/draws/transfers, principal returned, interest, servicing fees, net earned, paid this period, owed at period end, taxable interest year to date
- Batch run for every investor with a position or activity in the period; statements are saved and emailed as PDFs, with delivery status
- Optional automatic monthly run for the previous month
- Per-investor save, preview and email; "email statements" opt-out per investor

**Investor portal** (`/investor`)
- Investors sign in by invite link or a password set by staff
- Positions with rate, balance, share, maturity and loan status; earnings and payouts year to date; pending payouts; recent distributions; saved statements; 1099-INT PDFs
- Can be turned off in Settings

**Deployment**
- `docker-compose.yml` uses Docker-managed volumes (`loanserv-data`, `loanserv-db`) that are created automatically on any system — no host folders to prepare
- Runs with no configuration: `.env` is optional, a random secret key is generated on first start and kept in the data volume, Postgres waits until healthy before the app starts, port configurable with `LOANSERV_PORT`
- Removed environment-specific paths and names from the docs and defaults

**Fixes & internals**
- Portal links in invites, statements and emails now always include the company; per-company file folders are used reliably
- New columns are added to existing databases automatically on start

## v1.1.0 — 2026-12-09

**Multiple companies**
- Separate company files: each company has its own database (SQLite file or Postgres schema) with its own loans, investors, settings, trust account, ACH setup, statements and files
- Company switcher at the top of the sidebar; per-company accent color
- Companies page (super admins): create, rename, deactivate, see per-company totals, create a company and import a TMO file straight into it
- Nightly jobs (billing, late charges, notices, statements) run for every active company
- Borrower portal links include the company (`/portal?c=short-name`); emails add it automatically
- TMO importer CLI: `--company` / `--create`

**Multiple users**
- One login per person with a role per company: admin, staff or read-only
- Super admins manage all companies and users on *Users & access*; company admins add people to their own company from Settings

**Upgrading from 1.0.x**
- Automatic: the existing database becomes the first company and existing users keep their access (admins become super admins)

**Other**
- SQLite databases use WAL mode, so pages stay responsive while a large import runs

## v1.0.1 — 2026-12-09

- Fix: daily-balance loans showed "billed through" as the day after the cycle ended
- Investors tab: inline adjust form no longer squeezes investor names; tighter inline forms in tables
- Spacing between loan header buttons and the stat cards
- README screenshots and `scripts/seed_demo.py` to build a fictional demo portfolio

## v1.0.0 — 2026-12-09

First release.

**Servicing**
- Replayable ledger: balances are always rebuilt from boarding data plus transactions, so backdated payments, NSF reversals and term changes recalculate exactly
- Scheduled installments (amortizing, interest-only, balloon; 30/360, Actual/365, Actual/360) and monthly average-daily-balance billing for interest-only, line-of-credit and construction loans
- Payment allocation, suspense, curtailments, payoff quotes and letters, prepayment penalties, late charges with grace periods, fees and waivers

**Money movement**
- NACHA ACH debit files (PPD/CCD/WEB) with optional balanced offset, settlement, R-code returns with NSF fees
- Investor distribution credit files, trust-account ledger that records activity automatically, bank reconciliation

**Investors & draws**
- Multi-investor dollar funding with per-investor rates and servicer spread; buy-ins, returns of capital, investor-to-investor transfers
- Construction budgets, draw requests (inspection, % complete, fees), approval and funding pro rata / by one investor / by the house, commitment and holdback

**Borrowers & documents**
- Borrower portal: balances, statements, payment history, one-time ACH payments
- PDF billing statements emailed in bulk, payoff letters, year-end interest statements
- Properties, insurance with expiration notices to borrower and agent, notes, document uploads

**Reporting & tax**
- Dashboard, trial balance, delinquency aging, payment register, maturity, escrow, insurance, audit trail, email log
- 1098 data for borrowers; 1099-INT for investors (CSV with TINs + recipient PDFs)

**Migration**
- Direct importer for The Mortgage Office `.TMO` databases (web UI or CLI): archives every loan read-only at TMO's balances with full payment, billing, draw, investor, trust and ACH history
