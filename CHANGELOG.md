# Changelog

## 1.8.0 — 2026-12-20

Stronger staff sign-in. Portal sign-in for borrowers and investors is unchanged.

**Signing in**
- **Two-factor sign-in** for staff with any authenticator app: scan a QR code under *Your account* (your email address in the sidebar). Codes work once. You also get 10 one-time recovery codes.
- **Require two-factor for all staff** on *Users & access*. Anyone without it sets it up the next time they sign in.
- Admins can reset someone's two-factor sign-in. Company admins can do it for people who belong only to their company.
- The first admin account, and any account still using the password from `ADMIN_PASSWORD` or the default `change-me`, must choose a new password at the next sign-in. Admins can ask for a new password from anyone.
- New passwords need at least 12 characters. Common passwords and ones containing the person's email address are refused. Existing passwords keep working until they're changed.

**Sessions**
- Staff are signed out after 60 minutes without activity and after 12 hours in any case (`SESSION_IDLE_MINUTES`, `SESSION_MAX_HOURS`).
- *Your account* lists where you're signed in, with **Sign out everywhere**. Signing out now ends the session on the server, not just in the browser.

**Sensitive actions**
- Company ACH settings, investors' deposit accounts, making or downloading a NACHA file, 1098/1099 files, user changes and restoring a backup ask for your password (and code) again if you haven't typed it in the last 10 minutes (`CONFIRM_MINUTES`). Your form is kept.

**Activity ledger**
- Records staff sign-ins, failed sign-ins, password and two-factor changes, and user changes in every company the person belongs to.

**Documentation**
- New guides in [`docs/`](docs/README.md): installation, configuration (every setting, a first-run checklist, staff sign-in, roles), a user guide, a guide for borrowers and investors, migrating from TMO, and operations (nightly jobs, backups, keys, upgrades, troubleshooting). The README links to them.
- The demo can import a small made-up TMO company (`seed_demo.py "Name" --with-tmo`), and the TMO importer now has tests.

**Upgrade notes**
- Staff are signed out once by this upgrade.
- If nobody can sign in, run `docker compose exec loanserv python -m app.staff reset-2fa EMAIL` or `reset-password EMAIL`.
- Two-factor keys are encrypted with the same key as bank and tax numbers. If you change `SECRET_KEY` or `ENCRYPTION_KEY`, reset two-factor for your staff.

## 1.7.10 — 2026-12-14

**Investors**
- **End participation**: take an investor out of a loan without transferring their position to another investor. The house takes it over. Use **End** under the investor's name on the loan's Investors tab.
  - Dollar funding: their remaining balance comes back to the house on the end date, paid by ACH, check or wire, or settled outside LoanServ (no payment recorded). The end date can't be before the loan's last payment, so their balance is final. They keep their share of a payment made that same day.
  - Fixed percentage: their share stops for payments on or after the end date. If the date is in the past, distributions already made for later payments move to the house.
  - Their distributions, statements and 1099 figures stay as they were. They're listed under **Past investors** with what they received, their investor page shows the position as ended, and the portal no longer shows it.
  - A dollar investor can come back later with new funding.
- Delete is now offered only for investors who haven't received anything from the loan yet.

## 1.7.9 — 2026-12-13

A security and accuracy release from a full code review. Upgrading is recommended for everyone.

**Security**
- Editable email and notification templates run in a stricter sandbox, and only admins can edit them.
- Statement, payoff and tax-form PDFs show company settings as plain text, and PDFs can only load images from the company's own branding folder. SVG logos that reference other files or sites are refused.
- Sign-in codes are no longer in email subject lines, so they don't appear in the email log.
- Read-only users can't open or download NACHA files, and bank account numbers are left out of the activity ledger. Portal invite and reset links are no longer stored with sent notices or shown in on-screen messages.
- Notice attachments and portal downloads must come from the company's own files.
- A company admin can't change a superadmin's role, and saving Settings only changes the fields on that page.
- Sign-in lockouts and "remember this device" cookies work correctly behind a reverse proxy.
- Changing a portal password signs out the person's other portal sessions. Sign-out is available as a form post, and the server log warns when the first admin account is created with the default password.
- Updated components with known security fixes (Jinja2, WeasyPrint, FastAPI, python-multipart, cryptography, pypdf and others). Every build now checks dependencies for known vulnerabilities.

**Loan servicing**
- ADB loans past maturity carry the balloon principal on one bill only, instead of on every month's bill, and late charges no longer multiply.
- A payment that brings principal to zero only marks the loan paid off once interest (including ADB interest not yet billed), fees and prepayment penalties are also paid.
- A payoff no longer erases an escrow advance the payment didn't cover.
- Early payments made at the end of a month (for example January 31) pay the next installment instead of going to principal. Partial payments are held in suspense before fees, and reversing a payment lets the reopened month get its late charge.
- Payoff quotes never show negative interest.

**Investors and draws**
- A draw and a payment on the same day no longer pay investors more than the payment.
- Pro-rata draws skip investors with no balance and split pennies so the shares always add up.
- Reversing a draw restores the trust ledger and the construction budget. A returned ACH capital return gives the investor their balance back.

**Tax forms**
- Form 1098 Box 2 shows the starting principal for loans made during the year.
- Investor distributions paid by ACH count as paid (for 1099-INT and statements) when the batch settles, not when the file is made.

**Reliability**
- Money actions (ACH batches and settlement, draws, capital returns, payments, reversals) run one at a time per company, so a double click or two people at once can't draft, pay or fund something twice. Duplicate ACH drafts for the same authorization and date are refused.
- Saving no longer fails with "database is locked" when two people save at the same time on the built-in database.
- Upgrading from older versions fills in new rate and amount columns with their defaults instead of leaving them blank.
- PostgreSQL backups that include reversed transactions restore correctly.
- Nightly jobs, imports and notice sending report failures instead of getting stuck, and bad numbers in Settings no longer stop the nightly job.
- Daily jobs, ACH file names and reminder checks use the company's time zone.

**Upgrade notes**
- Set `SECURE_COOKIES=true` in production behind HTTPS, and change `ADMIN_PASSWORD` and `POSTGRES_PASSWORD` if they are still the defaults.
- ACH credit batches made before this version are already marked paid. New ones are marked paid when you settle them.
- New databases get these automatically. For an existing PostgreSQL database, run this in each company schema during a quiet period (optional; the app works without it):
  ```sql
  ALTER TABLE transactions DROP CONSTRAINT IF EXISTS transactions_reversal_of_id_fkey;
  ALTER TABLE transactions ADD CONSTRAINT transactions_reversal_of_id_fkey
    FOREIGN KEY (reversal_of_id) REFERENCES transactions(id) DEFERRABLE INITIALLY DEFERRED;
  ALTER TABLE insurance_policies DROP CONSTRAINT IF EXISTS insurance_policies_property_id_fkey;
  ALTER TABLE insurance_policies ADD CONSTRAINT insurance_policies_property_id_fkey
    FOREIGN KEY (property_id) REFERENCES properties(id) ON DELETE SET NULL;
  ```
  To add the unique indexes on statements (PostgreSQL or SQLite), remove any duplicate statements first, then:
  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS uq_statements_loan_date ON statements (loan_id, statement_date);
  CREATE UNIQUE INDEX IF NOT EXISTS uq_investor_statements_period ON investor_statements (investor_id, period_start, period_end);
  ```

## 1.7.8 — 2026-12-12

**Security**
- Form submissions from other websites are blocked, and pages send standard browser security headers (no framing, no content sniffing, strict referrer policy, and HSTS when cookies are secure-only).
- Changing a staff password signs that person out of their other sessions.
- Portal sign-in codes and "remember this device" are tied to the company they were issued for. Wrong codes are counted on the server, so clearing cookies doesn't reset the count. Borrowers and investors who chose "remember this device" verify once more after updating.
- Switching companies through a portal link fully signs the person out of the other company's portal.
- Forwarded IP addresses are trusted only from your own network (private ranges and localhost), and the activity ledger records the real client address rather than one a visitor could supply.
- Backup restores refuse oversized or tampered files.
- The update notice only ever links to GitHub, and the activity CSV export is protected against spreadsheet formulas.

**Dashboard**
- A color aging bar and buckets you can select to filter the delinquent loans, which now show the amount past due.
- A "Needs attention" list and a six-month collections chart.

**Loans**
- Construction loans show how much of the commitment has been drawn and the holdback left. Loans with investors show how much investors fund versus the house.
- A "Matures in N days" badge in the last 90 days, or "Past maturity".
- Quick-fill buttons for the payment amount (billed, total due, accrued interest, payoff). Payoff also ticks "This is a payoff"; the review step still comes before anything is posted.

**Quick search**
- Press Ctrl K (⌘K on a Mac) or / for a search box with live results for loans, borrowers and investors, plus shortcuts to common pages you're allowed to open.

**Portals**
- The borrower portal leads with the amount due and buttons to pay, set up autopay and request a payoff.
- The investor portal shows how the funded balance is spread across loans, the blended yield, and each position's lock-up.

**Look**
- Refined colors, cards and sidebar in both light and dark themes.

## 1.7.7 — 2026-12-11

**Activity ledger**
- A new **Activity** page (Administration, for admins) records every change made in the company: every record created, edited or deleted, with each field's value before and after. Each entry shows who made it (staff member, borrower or investor in their portal, or the system for nightly jobs and scheduled backups), the exact time to the second in the company's time zone, and the IP address and device it came from.
- Changes are captured where data is saved, so nothing slips past, including changes from features added later. A change that isn't saved leaves no entry.
- Entries can't be edited or deleted in LoanServ. Each one carries a fingerprint (SHA-256) that covers the entry before it, so changing, inserting or removing an entry anywhere in the history breaks the chain. **Verify the ledger** checks every entry and names the first one that doesn't match.
- Passwords, sign-in links and bank and tax ID numbers are never written to the ledger, only that they changed.
- Filter by person, type of user, record type, loan, date range or text; open the history of a single loan, borrower or investor (the new **History** buttons); see every detail of an entry, including its fingerprint; and export to CSV.
- Actions that don't change data but matter (downloads of 1098 and 1099 files and NACHA files, portal sign-ins, printed statements) appear too. A TMO import is recorded as one entry with how many records of each kind it created.
- The Audit trail report now opens the Activity page. The ledger starts with this version; earlier history isn't included.

## 1.7.6 — 2026-12-11

- Loans list: the property address is the same size as the rest of the row, and loan numbers are bold so they stand out.

## 1.7.5 — 2026-12-11

**Finding things**
- **Search** at the top of the sidebar finds loans (by number, borrower or property address), borrowers (name, email, phone) and investors in one place. Typing an exact loan number opens the loan. Press <kbd>/</kbd> to jump to it from anywhere.
- The Loans, Borrowers and Investors lists page through large books (25, 50, 100 or 200 per page) and sort by any column. The loans total still covers every matching loan.
- On phones, those lists show each row as a card instead of a wide table.
- The installed app has shortcuts (press and hold the icon) to Search, Loans, Requests and New loan.

**Fewer mistakes**
- **Review payment**: posting a payment from a loan's overview shows how it will be applied first (fees, interest, principal, escrow, unapplied funds), the principal and next due date before and after, and warnings for a likely duplicate, a future or old date, or an amount that doesn't match what's due. Nothing is saved until you choose *Post payment*.
- When a form can't be saved, the problem is shown next to the field it's about, and what you typed is kept. Passwords and bank or tax numbers are never kept.
- Confirmations are now in-page dialogs with clear wording and a specific button (*Delete backup*, *Send invites*), instead of the browser's pop-ups. For deletions, the cursor starts on *Cancel*.

**Easier to scan**
- Settings is split into sections (Company & logo, Payoff statements, Payments & ACH, Automation & portals, Investors, Email, People, Backups, Import from TMO) with a menu beside them. Old links still go to the right section.
- The loan's 13 tabs are grouped into seven: Overview, Activity (ledger, billing, schedule, statements), Money (ACH, escrow, draws), Investors, Collateral, Documents & notes, and Terms.
- Long result messages are short, with the details folded underneath (for example, which statements couldn't be emailed, grouped by reason).
- Table headers stay in view while you scroll, and amounts line up.
- Printing a page prints just its content, without the menu and buttons.
- Consistent capitalization and punctuation throughout: sentence-case labels, badges and menus, and full stops on messages.

**Dark mode**
- Light, Dark or Auto (match your device), at the bottom of the sidebar and of the portals. Remembered per browser.

**Phones, tablets and the installed app**
- New phone header: one slim sticky bar with the logo, company, search and a menu button. The menu opens full screen with the company switcher. It respects the notch and home indicator when installed as an app.
- Two-column pages (dashboard, loan overview, borrower and investor records, portals) stack into one column on phones. Stat cards fit as many per row as the width allows.
- Form fields go one per row on phones. Buttons and fields are larger on touch screens, and fields use 16px text so iPhones don't zoom in when you tap them.
- Loan tabs become one swipeable row on small screens, scrolled to the open tab.
- Fixed pages that were wider than a phone or tablet screen (loans filter, payments report, settings users, payoff request, long buttons).
- Tighter, consistent spacing between card rows.

**Accessibility**
- Every form field is tied to its label, and table checkboxes say which row they select. Headings are in order, links in text are underlined, and table action columns are named for screen readers.
- Pages declare their language. Colors meet contrast guidelines in both themes. Scrolling tables can be reached with the keyboard.

## 1.7.1 — 2026-12-10

**Portal sign-in**
- Fixed: on a server with more than one company, going to `/portal` or `/investor` directly (typed in or bookmarked, without the `?c=` from an email link) showed "Please use the portal link your lender sent you" instead of a sign-in page. These now always show a sign-in page: LoanServ finds the company where that email and password work, and asks which lender to open when there's more than one. *Forgot your password?* there sends a reset link from each company where the email has access. Wrong passwords and unknown emails get the same answer, and the usual lockout applies

**Borrower portal**
- On average-daily-balance loans, *Amount due* shows the upcoming bill as an estimate before its month closes, instead of $0.00. The payment amount is only filled in from an issued bill, so nobody pays an estimate early by mistake

**Printing statements**
- **Download as one PDF** on Borrower statements: every statement from one run merged into a single PDF sorted by borrower, for mailing paper copies — all of them, or only those that weren't emailed. *Printing double-sided* adds a blank back page where needed, so each statement starts on its own sheet. If a loan's statements were run twice that day, only the newest is included

## 1.7.0 — 2026-12-10

**Loan terms: payment type**
- The Terms tab has a **Payment type** field: *P&I — fully amortizing*, *P&I with balloon at maturity* or *Interest only — balloon at maturity*, with the term and (for a balloon) the amortization period
- Shows the standard payment for the chosen terms with a one-click **Use it**, and the estimated balloon due at maturity
- Changing the term moves the maturity date (unless you set one), and every change is in the audit log
- The new-loan form offers the same three payment types; a balloon must amortize over longer than its term
- The loan header names the payment type

**Loan overview & list**
- **Interest accrued to date** in the loan summary (the same figure a payoff today would use)
- *What's due* now shows the upcoming bill on average-daily-balance loans before its month closes, marked *estimate* (interest through month-end on today's balance). Bills, late charges and ACH drafts still use issued bills only, and the payment box isn't pre-filled with an estimate
- The Loans list has a **Property** column (primary property address, "+N" when there are more), and search finds loans by street, city or ZIP

## 1.6.0 — 2026-12-10

**Loan documents**
- New **Documents** tab on each loan (notes moved to their own **Notes** tab), with a count on the tab
- Drag and drop or choose several files at once (up to 20, 50 MB each), with a type, date and optional description
- Types: promissory note, deed of trust / mortgage, loan agreement, guaranty, closing statement, title & escrow, appraisal, insurance, entity & borrower documents, draws & inspections, modifications, correspondence, payoff & release, other — picked from the list or detected from the file name
- Filter by type; view PDFs and images in the browser; download; edit description, type and date; delete (the file is removed too); every change is in the audit log. Read-only users can view and download only
- Fixed: two uploads with the same name on the same day no longer overwrite each other

**Sharing documents in the portals**
- Each loan document can be shown in the **borrower portal** and/or to the **investors in that loan** — chosen when uploading or later under Edit; shared documents carry a badge and a "Shared in portals" filter
- The borrower portal gets a **Documents** section and the investor portal a **Loan documents** section; people only ever see documents shared from their own loans, and stop seeing them as soon as sharing is turned off. Portal views and downloads are in the audit log
- **Save to loan documents** on the payoff quote page keeps the payoff statement PDF on the loan, optionally shared with the borrower right away
- **Email them that it's ready**: when sharing, tick it to email the borrower and/or each investor in the loan — one email per person listing the documents, with a link to their portal (files are never attached). Only people who can sign in to that portal are emailed; anyone without a portal account yet is named on screen. Re-saving an already shared document doesn't email again. Two new editable templates: *Document shared with borrower* and *Document shared with investor*

## 1.5.1 — 2026-12-10

- Same app as 1.5.0, rebuilt: the 1.5.0 build stopped on a test-setup problem, so its Docker image was never published. Use this version.

## 1.5.0 — 2026-12-10

**Backups** (Settings → Backups)
- Back up a company in one click: all its data plus statements, documents, attachments and logos, in a single .zip (TMO import files and user accounts aren't included)
- Scheduled backups: daily, weekly or monthly at a chosen hour, keeping the last N; manual, uploaded and before-restore backups are never removed automatically
- Download and upload backups; restore over the company (its current data is saved first as a "before restore" backup, and the restore is checked before anything is committed) or, for super admins, as a new company
- Backups move between servers and between SQLite and Postgres; file links follow the company to its new folder; bank and tax ID numbers stay encrypted (readable only with the same encryption key, which the restore page warns about)
- `LOANSERV_BACKUP_DIR` keeps backups on another disk or NAS
- Optional password protection: once a company sets a backup password, every new backup (manual, scheduled and before-restore) is encrypted with AES-256 as a `.lsbackup` file. Restoring asks for the password (or uses the company's own); a wrong password, a damaged or a cut-off file stops the restore before anything changes

**Payoff statements**
- The payoff demand statement no longer uses red: the banner is dark navy and the first condition is bold and underlined

## 1.4.1 — 2026-12-10

- New LoanServ logo, used in the sidebar, on the staff sign-in page, as the browser tab icon and in the README
- Install LoanServ as an app on desktop, iPhone/iPad and Android (progressive web app): staff install the LoanServ app, and borrowers and investors install an app that opens their company's portal. Pages and data are never stored on the device; there's an offline page when the connection drops
- "Update available" in the sidebar, just above the version number, when a newer LoanServ release is published on GitHub (links to its release notes). Checked in the background every 6 hours; turn off with `LOANSERV_UPDATE_CHECK=false`

## 1.4.0 — 2026-12-10

**Security & data integrity hardening** (from an independent code review)
- Each company's data is isolated more strictly: file paths, uploads and the TMO imports folder are per company (`/data/files/<short-name>/imports`); portals return "not found" when turned off; many pages now check the record exists before acting
- Safer sign-in: redirects after login only go to this site; staff lockout after repeated failures; portal email lookups are exact matches
- Upload size limits (documents 50 MB, attachments 25 MB, TMO files 500 MB); CSV exports guard against spreadsheet formulas; read-only users can't download CSVs; 1098/1099 exports are audited
- Money columns are 64-bit (BIGINT) and rates allow longer values; existing Postgres databases are widened automatically on startup
- SQLite now enforces foreign keys, so orphaned records can't be created; the TMO "replace" import removes child records in the right order
- Servicing fixes: 30/360 February handling, payoffs mark the loan paid off with its date, reversals blocked on frozen loans and on already-reversed payments, returned ACH credits undo their distributions and trust entries, batches can't be settled twice, duplicate-draft checks limited to the month, draw status guards, NACHA amounts round half-up
- Each investor can hold only one participation per loan; investor statements skip reversed funding
- The nightly job keeps going if one loan fails, and reminders aren't sent twice on the same day

**Borrowers & investors**
- Individual or business: first, middle, last name and suffix for people; legal name, entity type, state of formation and a contact person (with title) for LLCs, trusts and IRAs
- Separate mobile number, second address line for investors, US state dropdowns everywhere, email and ZIP validation
- Existing records and TMO imports are split into the new fields automatically (TMO first/middle/last and contact names are used)
- New merge fields: first_name, last_name, contact_name; built-in emails now greet by first name (templates you edited are left alone)
- Borrowers and Investors lists: portal status tabs, "Names to review", and Invite selected (sent in the background with delivery status); "Invite to portal" on each loan's page

**Portal sign-in**
- "Forgot your password?" emails a reset link that works once for 1 hour; invite links expire after 7 days
- One email can reach several borrower or investor records, with an account picker and switcher
- Failed sign-ins lock out for 15 minutes after 5 tries (staff sign-in too)
- Optional two-step sign-in with emailed 6-digit codes and "remember this device for 30 days"; on by default for investors (needs SMTP)
- Staff send invite or reset links instead of setting passwords; removing access signs the person out immediately
- Shows when each person last signed in

**Investors**
- Optional share of late charges passed through to investors, from a chosen date forward; included in 1099-INT income

**Payoff statements**
- New payoff demand layout: statement date, borrower and servicer blocks, a "replaces all earlier statements" banner, an itemized breakdown (principal, interest from paid-to date, unpaid interest, prepayment premium, late charges, fees, payoff charges, credits), total, daily interest until the statement expires, and a late-charge warning if a payment falls due first
- Page 2: how the payoff is applied, itemized payoff charges and the property list; optional disclosures page
- Settings → Payoff statements: title, expiry (days after the payoff date), standard payoff charges, payable-to, signer, wire instructions and numbered conditions; license line and office hours on the Company card
- One-off charges (attorney fee, wire fee…) can be added when sending a payoff from Requests; the email, request and PDF totals always match

**Other**
- Times are shown in the company's time zone (Settings; default US Eastern) instead of UTC; TMO timestamps are imported as local time
- The compose file sets `TZ` (default America/New_York)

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
