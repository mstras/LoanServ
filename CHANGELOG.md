# Changelog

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
