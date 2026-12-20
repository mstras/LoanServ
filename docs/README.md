# LoanServ documentation

LoanServ is a self-hosted loan servicing system for private, business-purpose lenders. It handles payments, billing, statements, construction draws, investor participations, trust accounting, escrow, NACHA ACH files and tax-form data, with an importer for The Mortgage Office (`.TMO`) databases.

These guides are organized by who you are. Start with the one that matches your job.

## Administrators

You install LoanServ, keep it running, and set up companies, users and integrations.

| Guide | What's in it |
|---|---|
| [Installation](installation.md) | Docker Compose with PostgreSQL or SQLite, HTTPS behind a reverse proxy, installing the app on phones and desktops, local development, and a demo environment. |
| [Configuration](configuration.md) | Every environment variable, a first-run checklist (company details, email, NACHA, payoff statements, portals), staff sign-in and two-factor, and the roles and permissions matrix. |
| [Operations](operations.md) | Nightly jobs and time zones, backups and restores, upgrades, and troubleshooting. |
| [Migrating from The Mortgage Office](tmo-migration.md) | Importing a `.TMO` company file, what an archived import looks like, attachments, and names to review. |

## Servicing staff

You work loans day to day.

| Guide | What's in it |
|---|---|
| [User guide](user-guide.md) | Task-by-task walkthroughs: boarding loans, posting payments, draws, escrow, investors, statements, payoffs, ACH files, the trust account, requests, notifications, documents, reports and tax forms, and the activity ledger. |

## Borrowers and investors

You sign in to a portal to see your loan or your investments.

| Guide | What's in it |
|---|---|
| [Borrower and investor portals](portals.md) | Signing in, two-step codes, resetting a password, switching between accounts, making payments and setting up autopay, payoff requests, distributions, statements, 1099s, deposit accounts and returns of funds. This guide is written so a lender can share it with their borrowers and investors. |

## Conventions in these guides

- **Bold** text is a label you'll see on screen: a menu item, tab, field or button.
- Paths such as *Settings → Payments & ACH* mean "open Settings in the sidebar, then the Payments & ACH section".
- Commands assume the standard Docker Compose install, where the app's service is named `loanserv`.
- All names, numbers and email addresses in examples and screenshots are fictional.

> [!IMPORTANT]
> LoanServ is built for **business-purpose** lending. Consumer-purpose mortgages carry additional federal servicing rules (RESPA and Regulation Z periodic statements, escrow analysis, ARM notices and more) that LoanServ does not fully implement. See [Compliance notes](../README.md#compliance-notes).
