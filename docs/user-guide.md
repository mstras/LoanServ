# User guide

Day-to-day servicing in LoanServ, written as tasks. For setup, see [Configuration](configuration.md).

- [Getting around](#getting-around)
- [Borrowers](#borrowers)
- [Boarding a loan](#boarding-a-loan)
- [The loan page](#the-loan-page)
- [Payments](#payments)
- [Fees, late charges and adjustments](#fees-late-charges-and-adjustments)
- [Monthly average-daily-balance billing](#monthly-average-daily-balance-billing)
- [Construction draws](#construction-draws)
- [Escrow, properties and insurance](#escrow-properties-and-insurance)
- [Investors](#investors)
- [Statements](#statements)
- [Payoffs](#payoffs)
- [ACH and NACHA files](#ach-and-nacha-files)
- [Trust account](#trust-account)
- [Portal requests](#portal-requests)
- [Notifications and email templates](#notifications-and-email-templates)
- [Loan documents and notes](#loan-documents-and-notes)
- [Reports and tax forms](#reports-and-tax-forms)
- [Activity ledger](#activity-ledger)

## Getting around

![Dashboard](screenshots/dashboard.png)

The **Dashboard** shows unpaid principal, the weighted average rate, collections this month and delinquent principal. Below that are a portfolio aging bar (select a bucket to filter the delinquent list), what's due in the next 14 days, a **Needs attention** list, recent payments and six months of collections.

The sidebar groups everything by job:

| Group | Pages |
|---|---|
| (top) | **Dashboard**, **Requests** (with a count of open portal requests) |
| Servicing | **Loans**, **Borrowers**, **Construction draws**, **Borrower statements** |
| Money movement | **ACH payments**, **Trust account** |
| Investors | **Investors**, **Distributions**, **Investor statements** |
| Communication | **Notifications**, **Email templates** |
| Insights | **Reports** |
| Administration | **Activity**, **Settings** (admins); **Companies**, **Users & access** (super admins) |

**Switch companies** with the selector at the top of the sidebar. Everything you see and do applies to the company selected there.

**Your account:** select your email address at the bottom of the sidebar to change your password, set up two-factor sign-in and see where you're signed in (see [Staff sign-in](configuration.md#staff-sign-in)).

**Search.** Press <kbd>Ctrl</kbd> <kbd>K</kbd> (<kbd>⌘</kbd> <kbd>K</kbd> on a Mac) or <kbd>/</kbd> anywhere to open quick search, with live results for loans, borrowers and investors and shortcuts to common pages. Press <kbd>Enter</kbd> for the full **Search** page. Typing an exact loan number opens that loan.

![Quick search](screenshots/quick-search.png)

![Search page](screenshots/search.png)

**Lists** (Loans, Borrowers, Investors) sort by any column header and show 25, 50, 100 or 200 per page. On a phone each row becomes a card.

**Theme.** Choose **Light**, **Dark** or **Auto** (match your device) at the bottom of the sidebar. The choice is remembered per browser.

**Confirmations.** Actions that send email, move money or delete something ask you to confirm in a box on the page. For deletions, the cursor starts on **Cancel**.

## Borrowers

**Borrowers** lists everyone with filters for **All**, **No portal access**, **Invited**, **Portal active** and **Names to review**.

A borrower is either **An individual** (first, middle, last and suffix) or **A business, trust or IRA** (legal name, entity type, state of formation and a contact person). The record also holds phones, email, mailing address, co-borrowers, the SSN or EIN (stored encrypted, shown only as the last four digits), and whether to **Email statements**.

![Borrower record](screenshots/borrower-form.png)

**Names to review** lists names that couldn't be split into first and last name, usually one-word names from a TMO import. Open each one and fix it.

**Portal access.** On a borrower's page, use **Email portal invite** (or **Resend invite**). From the Borrowers list, tick several and choose **Invite selected**. Invites go only to people with an email and no portal access, and each link expires in 7 days. Use **Email a password reset link** if someone is locked out, and **Remove access** to sign them out immediately. Staff never see or set portal passwords.

## Boarding a loan

1. Open **Loans** and choose **Board a loan**.
2. **Borrower:** pick an **Existing borrower**, or enter a new one.
3. **Terms:** fill in the loan.

   | Field | Notes |
   |---|---|
   | **Loan number**, **Loan type** | Loan type is free text (for example Bridge, Construction, Commercial). |
   | **Original principal ($)**, **Note rate (%)** | |
   | **Payment type** | **P&I — fully amortizing**, **P&I with balloon at maturity** or **Interest only — balloon at maturity**. |
   | **Term (months)**, **Amortization (months)** | For a balloon, amortization must be longer than the term. |
   | **Interest calculation** | **30/360 (scheduled)**, **Actual/365 (daily simple)** or **Actual/360**. |
   | **Funding date**, **First payment date** | Both required. |
   | **P&I payment ($)** | Leave blank to calculate it. |
   | **Monthly escrow ($)** | Added to each installment. |
   | **Billing** | **Scheduled installments**, or **Monthly bill on average daily balance** for interest-only, line-of-credit and construction loans (see [below](#monthly-average-daily-balance-billing)). |
   | **Total commitment incl. future draws ($)** | For construction and LOC loans. Draws can't exceed it. |

4. **Fees & servicing:** **Late charge type** (**% of P&I** or **Flat $**), the amount, a **Minimum late charge**, **Grace days**, a **Prepayment penalty** (% of the amount prepaid) and its **Penalty period**, a **Servicing fee strip** (% per year, for investor loans), and what to do with **Extra funds** (**Apply to principal** or **Hold in suspense**).
5. **Boarding:** choose **New loan — starts from the original principal**, or **Existing loan transferring in — use the balances below** and enter the **Current principal**, **Next payment due**, **Interest paid through**, **Escrow balance**, **Suspense balance**, **Unpaid late charges** and **Unpaid accrued interest**.
6. Choose **Board loan**.

If something is missing or invalid, the problem appears next to the field and what you typed is kept.

To change terms later, use the loan's **Terms** tab and **Save terms**.

> [!WARNING]
> Changing terms re-applies the whole ledger under the new terms. A rate change, for example, affects every installment since funding. Every change is recorded in the [activity ledger](#activity-ledger).

## The loan page

![Loan overview](screenshots/loan-overview.png)

The header shows the loan's status ("Current" or how many days late), a maturity badge in the last 90 days, the terms, and buttons for **Payoff quote**, **History** (admins) and **Preview statement**.

The cards show principal, next due, amount due, escrow, and unpaid interest or suspense and fees. Construction loans show how much of the commitment has been drawn, and loans with investors show how much investors fund versus the house.

The tabs are grouped:

| Tab | Sub-tabs |
|---|---|
| **Overview** | Post a payment, what's due, loan summary. |
| **Activity** | **Transactions** (the ledger), **Billing**, **Schedule**, **Statements** |
| **Money** | **ACH**, **Escrow**, **Draws** |
| **Investors** | Participations, funding, transfers, past investors. |
| **Collateral** | **Property & insurance** |
| **Documents & notes** | **Documents**, **Notes** |
| **Terms** | Edit the loan's terms. |

## Payments

### Post a payment

1. On the loan's **Overview**, under **Post a payment**, enter the **Amount**. Quick-fill buttons fill in the **Billed** amount, the **Total due** (**Est. due** on daily-balance loans before the month closes), **Accrued** interest or the **Payoff** amount. **Payoff** also ticks the payoff box.
2. Set the **Effective date** (the date the money was received), the **Method**, a **Reference / check #** and an optional **Memo**.
3. Tick **This is a payoff** to apply escrow, accrue interest to the date and close the loan. Tick **Email receipt to borrower** to send a receipt.
4. Choose **Review payment**.
5. Check how it will be applied, and the principal and next due date before and after.
6. Choose **Post payment**, or **Change** to go back.

Nothing is saved until you choose **Post payment**. The review warns you about:

- a payment for the same amount and date already posted on the loan;
- an effective date in the future, or more than 30 days ago;
- an amount different from what's due;
- money that can't be applied yet and will be held as unapplied funds.

![Payment review](screenshots/payment-review.png)

### How a payment is applied

```mermaid
flowchart TD
    A[Payment + any money already in suspense] --> B{Payoff?}
    B -- yes --> P[Escrow balance applied, then late charges, fees,<br/>prepayment penalty, interest, principal.<br/>Anything left is held for a refund]
    B -- no --> C{Billing}
    C -- Scheduled installments --> D[Each whole installment due:<br/>interest, then principal, then escrow]
    D --> E{Is the loan current now?}
    E -- yes --> F[Late charges, then other fees]
    E -- "no: not enough for the next installment" --> S
    F --> G{Money left and loan current?}
    C -- Average daily balance --> H[Oldest bill first:<br/>interest, escrow, principal]
    H --> I[Late charges, then other fees]
    I --> G
    G -- "Extra funds: Apply to principal" --> J[Principal curtailment,<br/>plus any prepayment penalty]
    G -- "Extra funds: Hold in suspense" --> S[Suspense / unapplied funds]
```

- Installments are paid **whole**. A payment that doesn't cover the next installment sits in suspense (shown as unapplied funds) until there's enough. Suspense is added to the next payment automatically.
- An early payment near the end of a month pays the next installment rather than going to principal.
- A loan is marked paid off only once principal, interest (including unbilled interest on average-daily-balance loans), fees and any prepayment penalty are all paid.

### Backdated payments, reversals and the ledger engine

LoanServ never edits a loan's balances directly. They're always rebuilt by replaying the boarding snapshot and every transaction that hasn't been reversed, in effective-date order. That means:

- A **backdated payment** re-allocates everything after it correctly.
- To undo a payment, open **Activity → Transactions**, expand **reverse** on the row, give a reason and choose **Reverse #…**. The payment stays in the ledger, marked reversed, and everything after it is recalculated.
- Investor distributions are reconciled as differences, so money already paid to investors is never silently rewritten. A reversal creates offsetting distribution rows.

> [!NOTE]
> Because the ledger is replayed, posting or reversing something with an old effective date can change balances, late charges and investor distributions after that date. The payment review warns you when the date is more than 30 days back.

## Fees, late charges and adjustments

These are on **Activity → Transactions**:

| Action | What it does |
|---|---|
| **Charge a fee / late charge** | Adds a **Fee**, or a **Late charge (current installment)**, with an amount, date and description. |
| **Waive fees** | Waives an amount of **Late charges** and/or **Other fees**, with a reason. |
| **Draw / advance principal** | Advances principal outside the construction-budget workflow. |
| **Refund suspense** | Pays unapplied funds back to the borrower, with a check number. |
| **Manual adjustment** | Signed amounts to principal and other balances, with a required reason. Positive principal increases the balance. |
| **Assess late charges now** | Runs the late-charge check for this loan immediately. It also runs every night. |

**Late charges** are assessed automatically each night after the grace period: a percentage of P&I (with the minimum) or a flat amount, one per missed installment. If **Email a past-due notice when a late charge is assessed** is on, the borrower gets a notice.

## Monthly average-daily-balance billing

Loans with **Billing** set to **Monthly bill on average daily balance** (shown as "Monthly daily-balance billing") are billed in arrears:

- Each night, LoanServ closes every finished calendar month: interest on the month's average daily balance, at Actual/360 or Actual/365, billed and due on the loan's due day the following month.
- Payments go to the oldest bill first, then late charges and fees. Extra goes to principal once every bill is paid.
- Late charges are a percentage of the bill.
- Payoffs include interest accrued since the last bill.
- The amount due before a month closes is shown as an **Estimate**: interest through the end of the month on today's balance.

**Activity → Billing** shows what's been billed, what's unpaid and what has accrued since the last bill, with each bill's period, average daily balance and finance charge.

![Billing](screenshots/billing.png)

## Construction draws

On the loan's **Money → Draws** tab:

1. Set the commitment on the **Terms** tab (**Commitment (total incl. draws)**) if it wasn't set at boarding.
2. Build the **Construction budget** with **Add budget line** (category, description, amount).
3. Record a **New draw request**: amounts per budget line, **Inspection date**, **Inspector**, **% complete**, **Draw fee** and notes. Then choose **Submit request**.
4. Under **Draw requests**, choose **Approve**, then **Fund** with who funds it: **Investors pro rata**, **One investor** or **House**. Or choose **Reject**.

Use **Fund a draw without a budget request** for a one-off advance. LoanServ won't let a draw exceed a budget line or the commitment.

The **Construction draws** page in the sidebar shows draws awaiting a decision, open facilities with their commitment, amount advanced, holdback and budget remaining, and recently funded draws.

![Draws](screenshots/draws.png)

## Escrow, properties and insurance

**Money → Escrow** lists tax and insurance items with payee, policy or parcel number, frequency, next due date and amount. Add one with **Add escrow item**, and pay one with **Pay**. The escrow balance can go negative (an advance). The tab compares the monthly amount needed (no cushion) with what's collected.

![Escrow tab](screenshots/loan-escrow.png)

**Collateral → Property & insurance**:

- **Add property** for each property (address, county, APN, type, occupancy, value and appraisal date). A loan can have several.
- **Add / renew policy** for insurance (type, carrier, policy number, expiration, coverage, insured, property, agent and agent email). If insurance notices are on, the borrower and agent are emailed before a policy expires.

## Investors

LoanServ supports two kinds of participation:

| Kind | How it works |
|---|---|
| **Dollar funding** | The investor owns that many dollars of the loan. Their share floats as draws and paydowns happen. They earn their own rate; the difference from the note rate is your spread. Late charges and fees stay with you unless you pass a share through. |
| **Fixed % of payments** | The investor gets a fixed percentage of each payment. |

![Loan investors](screenshots/investors.png)

### Add an investor to a loan

1. Create the investor on **Investors → New investor** (name, contact details, tax ID, bank account for ACH, and distribution schedule).
2. On the loan's **Investors** tab, under **Add an investor**, choose the **Investor**, the **Mode**, the **Amount ($ or %)**, the **Investor rate %** (blank = note rate minus the servicing strip), the **Effective** date and an optional **Lock-up** in months or until a date.
3. Choose **Add investor**.

### Change a position

| Task | Where |
|---|---|
| Add funds or return capital | **Adjust** column: choose **Add funds** or **Return capital**, the amount and rate, and choose **Save**. A return of capital can be paid by ACH (queued for the next credit file), check, wire, or recorded only. |
| Change the lock-up | **Return requests** column: **change**. Clear the date to allow requests any time. |
| Move part of a position to another investor | **Transfer between investors**: **From**, **To**, **Amount**, **Effective**, then **Transfer**. The borrower's balance doesn't change. |
| Take an investor out without moving their position to someone else | **End** under the investor's name. See below. |
| Remove a position added by mistake | **Delete**, offered only when the investor hasn't received anything from the loan yet. |

### End a participation

**End** takes an investor out of a loan without transferring their position to another investor. The house takes it over.

- **Dollar funding:** their remaining balance comes back to the house on the **End date**. Choose how it went back: **Pay it by ACH**, **Paid by check**, **Paid by wire**, or **Settled outside LoanServ (record no payment)**. The end date can't be before the loan's last payment, and they keep their share of a payment made on the end date itself.
- **Fixed percentage:** their share stops for payments on or after the end date. If you pick a past date, distributions already made for later payments move to the house.

Their past distributions, statements and 1099 figures stay as they were. They appear under **Past investors** with what they received. A dollar investor can come back later with new funding.

### Distributions

As each payment posts, it's split automatically: principal by share, and interest scaled from the note rate to each investor's rate. Distributions become payable once the investor's period closes, on the company default schedule or their own (daily, weekly, semi-monthly, monthly, quarterly, semi-annually or annually).

The **Distributions** page shows what's **Due now** and what's **Collected, not yet due** for each investor, set **Payable as of** a date. To pay:

- **By ACH:** tick the investors (only those with a bank account on file can be ticked), set the **Effective date**, and choose **Generate NACHA credit file** (see [ACH](#ach-and-nacha-files)). Returns of capital waiting for ACH go in the same file; **Remove** takes one out of the queue.
- **By check or wire:** expand **paid by check/wire…**, choose **Check** or **Wire**, optionally **Email payment notice**, and choose **Mark paid**. Tick **Include … not yet due** to pay held amounts early. For ACH, **pay now** does the same.

![Distributions](screenshots/distributions.png)

**Late charges to investors.** On *Settings → Investors*, admins can pass a percentage of late charges collected through to investors from a chosen date forward. It shows as "Late charges & other" and counts as 1099-INT income.

**Investor bank changes.** When an investor changes their deposit account in the portal and changes are held for review, their investor page shows **Bank change requested in the investor portal**. Confirm with the investor by phone, using a number you already have on file, before choosing **Approve new account** (or **Reject**). Distributions keep going to the current account until you approve.

### Investor statements

**Investor statements** generates statements for every investor with a position or activity in a period: beginning and ending funded balance, new funding, draws and transfers, principal returned, interest, servicing fees, net earned, what was paid and what's still owed, and year-to-date taxable interest. Set the **Period start** and **Period end**, tick **Email each investor their statement**, and choose **Run statements**. Statements are saved, emailed as PDFs and shown in the investor portal. They can also run automatically each month (*Settings → Automation & portals*).

![Investor statements](screenshots/investor-statements.png)

## Statements

### One loan

On the loan's **Activity → Statements** tab, choose a **Statement date** and **Generate** (tick the box to email it). **Preview statement** in the loan's header shows one without saving.

![Statements tab](screenshots/loan-statements.png)

### The whole portfolio

1. Open **Borrower statements**.
2. Set the **Statement date**, tick **Email borrowers who opted in**, and choose **Run for N active loans**.

Statements show the amount due, a past-due breakdown, a delinquency notice, year-to-date totals, activity and a remittance coupon. They appear in the borrower portal too. Monthly runs can be automatic (*Settings → Automation & portals*).

**Print for mailing:** under **Print statements**, pick the run, choose **Only those not emailed** or **All statements**, optionally tick **Printing double-sided**, and choose **Download as one PDF**. It's sorted by borrower.

![Billing statement PDF](screenshots/statement.png)

## Payoffs

1. On the loan, choose **Payoff quote**.
2. Set the **Payoff date** and choose **Recalculate**. The quote shows principal, interest through the date, unpaid late charges, other fees, any prepayment penalty, less escrow and suspense, the total, the statement's expiry and the per diem after it.
3. Choose **Payoff letter (PDF)** for the payoff demand statement.
4. Optionally save it to the loan with **Save to loan documents**, choosing whether to show it in the borrower portal or to the loan's investors, and whether to email them that it's ready.

To post the payoff when it arrives, post a payment with **This is a payoff** ticked.

![Payoff quote](screenshots/payoff-quote.png)

![Payoff letter](screenshots/payoff-letter.png)

## ACH and NACHA files

LoanServ creates NACHA files for you to upload to your bank's online banking. It doesn't connect to the bank itself.

```mermaid
flowchart LR
    A[Recurring authorizations<br/>and portal payments] --> B[Generate NACHA<br/>debit file]
    B --> C[Download] --> D[Upload at your bank] --> E[Mark uploaded to bank]
    E --> F[Settle:<br/>payments are posted]
    F --> G{Returned?}
    G -- "R-code" --> H[Return: payment reversed,<br/>optional NSF fee]
    B -. "not sent to the bank" .-> V[Void]
```

### Set up a borrower's ACH

On the loan's **Money → ACH** tab, under **Add recurring ACH authorization**, enter the **Name on account**, **Routing #**, **Account #**, **Type**, **Draft day of month**, **Amount** (**Regular amount due** or **Fixed amount**), **SEC code** (**PPD (consumer, signed)** or **CCD (business account)**) and **Authorized via**. Keep the signed authorization on file. Account numbers are encrypted.

![ACH tab](screenshots/loan-ach.png)

Borrowers can also add accounts, sign up for autopay and schedule one-time payments in the portal (WEB entries).

### Collect payments (debits)

1. Open **ACH payments**. Set the **Effective (settlement) date** and choose **Refresh**. It lists **Recurring drafts** due on that draft day, and **Queued one-time payments (borrower portal)**. Tick **Show all active authorizations** to see everyone.
2. Check the amounts and choose **Generate NACHA debit file**. One batch is made per SEC code.
3. Open the file, choose **Download**, and upload it to your bank.
4. Choose **Mark uploaded to bank**.
5. When the bank confirms settlement, choose **Settle**. The payments are posted to the loans and ACH receipts are emailed if they're turned on.

**Returns.** If a debit is returned, find the entry on the file, choose the return code, optionally an **NSF fee**, and choose **Return**. The payment is reversed and the borrower is emailed. For the codes R02, R03, R04, R07, R10, R16, R20 and R29 (closed, invalid or unauthorized accounts), the authorization is also turned off.

**Void.** Choose **Void** only if the file was **not** sent to the bank.

![NACHA file](screenshots/ach-file.png)

### Pay investors (credits)

On **Distributions**, tick investors and choose **Generate NACHA credit file**, then download, upload, **Mark uploaded to bank** and **Settle** in the same way. Distributions in an ACH credit file count as paid (for 1099-INT and statements) when the file is settled, not when it's made.

**Deposit notices** are emailed to investors with each credit file: when the file is marked uploaded (the default), when it's generated, or only when you choose **Send deposit notices** (*Settings → Automation & portals*).

![Deposit notices](screenshots/deposit-notices.png)

> [!IMPORTANT]
> NACHA requires a commercially reasonable fraud-detection or account-validation step the first time a borrower uses a new account for a WEB (portal) debit. Confirm your bank's file requirements (balanced or unbalanced, line endings) and send them a test file before going live.

## Trust account

**Trust account** is the custodial ledger. Borrower payments, draws, escrow disbursements, refunds, investor funding and investor payouts post to it automatically.

![Trust account](screenshots/trust.png)

- **Create** the account at the bottom of the page (name, bank, opening balance), and mark it **Default account for automatic entries**.
- **Manual entry**: date, **Into trust** or **Out of trust**, amount, payee, check number and memo.
- **Filter** by date, payee, memo or reference, and by **Cleared** status.

**Reconcile to a bank statement:**

1. Under **Reconcile to bank statement**, enter the **Statement date** and **Statement ending balance**, and choose **Reconcile**.
2. Tick the items that appear on the bank statement and choose **Mark selected cleared**.
3. Repeat until the **Difference** is $0.00.

## Portal requests

**Requests** lists what borrowers and investors ask for in the portals. Filter by **Open** or **All**.

![Requests](screenshots/requests.png)

**Payoff request (borrower).** Open it to see the good-through date, reason and any title company or closing agent. Under **Payoff statement**, adjust **Good through** and **Recalculate**, add a one-off charge if needed, write an optional message, choose whether to also send it to the closing agent, and choose **Send payoff statement**. The letter is emailed and saved.

![Payoff request](screenshots/payoff-request.png)

**Return of funds (investor).** Under **Return the funds**, enter the amount from each position (lock-ups are shown), choose **Pay by** (**ACH — next credit file**, **Check**, **Wire** or **Record only**), the **Effective date** and a reference, and choose **Return funds**. Each position drops by the amount, and so does the investor's share of future payments.

You can also **Mark in progress**, **Mark done (handled elsewhere)**, **Decline and notify** (with a reason), **Reopen**, and keep **Staff notes** that the requester doesn't see.

## Notifications and email templates

**Notifications** sends email to borrowers or investors in bulk, and keeps the delivery history.

1. Choose **Notify borrowers** or **Notify investors**.
2. Under **Recipients**, choose **Send to**. For borrowers: **Borrowers with active loans**, **Delinquent borrowers** (at least a number of **Days** late), **Borrowers with loans maturing soon** (within **Days**), **Borrowers on selected loans**, **Selected borrowers** or **All borrowers (including paid off)**. For investors: **Investors with active positions**, **Investors in selected loans**, **Selected investors** or **All investors**.
3. Under **Message**, optionally **Start from a template**, then write the **Subject** and **Message**, with merge fields. Add an optional **Attachment**. Tick **Also show in the portal** to post it there too, or save it as a template.
4. Choose **Preview recipients**, check the list, and send.

Each recipient's delivery status is kept, and failed sends can be retried.

![Compose](screenshots/compose.png)

**Email templates** lists every automatic email (statements, receipts, reminders, past-due and returned-payment notices, insurance renewals, portal invites, deposit notices, payoff letters, request acknowledgements and more) plus custom templates. Admins can edit a template with merge fields and a live preview, choose **Send me a test**, and **Restore default**. A broken edit falls back to the built-in wording, so automatic emails never stop.

![Template editor](screenshots/template-editor.png)

## Loan documents and notes

The **Documents & notes → Documents** tab holds each loan's files.

1. Drag several files onto the drop area (up to 20 at a time, 50 MB each). Their type (note, deed of trust, title, appraisal, insurance, closing statement, draws and more) is detected from the file name, or choose it.
2. Optionally share a document with the borrower and/or the loan's investors in their portals, and email them that it's ready.
3. View PDFs and images in the browser, rename, change the type, or delete.

Saved payoff statements land here too. Documents are included in backups.

![Loan documents](screenshots/loan-documents.png)

**Notes** keeps dated notes on the loan. Notes and documents can still be added to archived TMO loans.

## Reports and tax forms

**Reports** has:

| Report | What it shows |
|---|---|
| Trial balance | Every active loan's principal, accrued interest, escrow, suspense and fees. |
| Delinquency | Aging buckets with past-due amounts and contact info. |
| Payment register | Payments by date range with allocation, for bank reconciliation. |
| Interest received / 1098 data | Box 1–3 and 8 data, a CSV for e-filing (with tax IDs) and per-loan PDFs. |
| 1099-INT for investors | Interest paid to each investor, a CSV for e-filing and recipient PDFs. |
| Insurance expiring | Policies expired or expiring in the next 30 days. |
| Trust account | Custodial ledger and bank reconciliation. |
| Escrow items | Tax and insurance disbursements by due date. |
| Maturity schedule | Upcoming maturities and balloons. |
| Activity | The activity ledger (admins). |
| Email log | Statements, notices, receipts and failures. |
| Investor remittance | Undistributed investor funds. |

Most reports can be downloaded as CSV. Read-only users can't download the 1098 and 1099-INT CSV files, which contain tax ID numbers, and those downloads are recorded.

> [!IMPORTANT]
> LoanServ produces the **data** and recipient statements for Forms 1098 and 1099-INT, not official IRS forms. File through IRS IRIS/FIRE or a 1098/1099 e-filing service. A 1098 is generally required only for interest received from individuals on loans secured by real property.

## Activity ledger

**Activity** (admins) records every change made in the company: each record created, edited or deleted, field by field, with who made it (a staff member, a borrower or investor in their portal, or the system for nightly jobs and scheduled backups), the time to the second, the IP address and the device. It also records actions that don't change data but matter, such as 1098, 1099 and NACHA downloads, portal sign-ins and printed statements. A TMO import is recorded as one entry with counts per record type.

![Activity](screenshots/activity.png)

- **Filter** by person, user **Type**, **Record type**, **Loan**, date range or text. Select a record's name to see its whole history.
- **History** buttons on each loan, borrower and investor open that record's history.
- **Details** on an entry shows everything, including its fingerprint.

  ![Activity entry details](screenshots/activity-entry.png)

- **Export CSV** downloads the filtered entries.
- Passwords, sign-in links and bank and tax ID numbers are never written to the ledger, only the fact that they changed.

**Verify the ledger.** Each entry carries a fingerprint (SHA-256) that covers the entry before it. **Verify the ledger** checks every entry and reports either "The ledger is intact" or the first entry that was changed, inserted out of place or removed.

> [!NOTE]
> Entries can't be edited or deleted in LoanServ, so the ledger is tamper-evident. Someone with direct database access could in theory rebuild the whole chain. For proof against that, note the **Latest fingerprint** somewhere outside LoanServ from time to time. The ledger starts with version 1.7.7; earlier changes aren't in it.
