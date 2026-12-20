# Borrower and investor portals

This guide is for **borrowers** and **investors** who sign in to their lender's portal. Lenders can share it as is. Your lender may have turned some features off, so you might not see everything described here.

- [Getting access](#getting-access)
- [Signing in](#signing-in)
- [Borrower portal](#borrower-portal)
- [Investor portal](#investor-portal)
- [Installing the portal as an app](#installing-the-portal-as-an-app)

## Getting access

Your lender sends you an **invitation email** with a link.

1. Open the link within **7 days** (it works once).
2. Choose a password of at least 10 characters and confirm it.
3. You're signed in.

If the link has expired, ask your lender to send a new invite. Staff can't see or set your password.

## Signing in

Use the sign-in link from your lender's emails. It already knows which lender you're with.

![Sign-in page](screenshots/portal-signin.png)

1. Enter your **Email** and **Password**, and choose **Sign in**.
2. If two-step sign-in is on, we email you a **6-digit code**. Enter it under **Sign-in code** within 10 minutes and choose **Verify**. Tick **Don't ask again on this device for 30 days** on a device only you use. To get a new code, choose **Start over / send a new code**.

**Two-step sign-in** is always on for investor portals unless the lender turns it off, because investors can request money and change bank details. Lenders can turn it on for borrowers too.

**Bookmarked the portal without the link?** Going to `/portal` or `/investor` on your lender's site works too: sign in with your email and password, and if you have accounts with more than one lender on the same system, **Choose a lender**.

**Several accounts?** If your email is on more than one loan or account (for example, several LLCs), you'll **Choose an account** after signing in, and you can switch at any time from the top of the page.

**Forgot your password?** Choose **Forgot your password?** on the sign-in page, enter your email and choose **Email me a reset link**. The link works for 1 hour. If nothing arrives, check your spam folder or contact your lender.

**Locked out?** After several wrong passwords or codes, sign-in is paused for 15 minutes.

**Change your password** at the bottom of the portal page, under **Change password** (current password, then a new one of at least 10 characters). This signs out your other devices.

## Borrower portal

The borrower portal is at `/portal`.

![Borrower portal](screenshots/portal.png)

### Your loan

Each loan shows the **Amount due** and its due date, your **Principal balance**, **Interest rate** and an **Est. payoff today** (call your lender for an official quote). If the account is past due, a notice shows the amount to pay. Below that are your **Notices**, **Payment history** and **Statements** (download each as a PDF).

On loans billed monthly on the average daily balance, the amount due before the month ends is marked **(estimate)**: your bill is issued after the month ends.

### Make a one-time payment

1. Choose **Make a payment**, or expand **Make a payment from your bank account**.
2. Enter the **Amount** and **Payment date**.
3. Choose an account under **From account**, or **New bank account…** and enter the **Name on account**, **Routing number**, **Account type** and **Account number** (twice).
4. Tick the box authorizing the single debit, and choose **Schedule payment**.

The payment shows as scheduled until your lender processes it. To cancel a scheduled payment, contact your lender before the payment date.

### Bank accounts and automatic payments

Under **Bank accounts & automatic payments**:

1. Expand **Add a bank account** and enter the **Name on the account**, **Account type**, **Routing number** and **Account number** (twice).
2. Under **Use this account for**, choose the loan.
3. To pay automatically, tick **Pay automatically each month** and choose the **Draft day of the month**. Your regular amount due is drafted each month. This replaces any automatic payment already set up on that loan.
4. Tick the authorization and choose **Save bank account**.

![Bank accounts and automatic payments](screenshots/portal-bank.png)

Remove an account from the list at any time to stop using it, including for automatic payments. One-time payments already scheduled from that account are still drafted, so call your lender to cancel those. To stop an automatic draft, remove the account or call your lender at least 3 business days before the draft date.

### Request a payoff statement

1. Choose **Request payoff**, or expand **Request a payoff statement**.
2. Choose the **Payoff date (good through)** and a **Reason**.
3. Optionally, enter a title company or closing agent (**Name / company**, **Email**, **Phone**) to send a copy to, and any **Notes**.
4. Choose **Request payoff statement**.

Your request appears under **Your requests**. When your lender sends the statement, it's emailed to you and you can download it there (**Payoff statement PDF**). You can **Cancel** a request your lender hasn't handled yet.

![Borrower requests](screenshots/portal-requests.png)

### Documents and notices

Documents your lender shares with you (for example the recorded deed of trust or a payoff letter) appear on your loan. **Notices** from your lender appear on the page too, with any attachment under **Download attachment**.

## Investor portal

The investor portal is at `/investor`.

![Investor portal](screenshots/investor-portal.png)

### Your account

The top of the page shows your **Funded balance** across active loans, your blended yield, what you've **Earned** this year (net), what's been **Paid to you**, and any **Pending payout**. **Capital allocation** shows how your balance is spread across loans.

| Section | What's in it |
|---|---|
| **Positions** | Each loan with its property, **Your rate**, **Your balance**, **Share**, maturity, lock-up (**Locked until** a date, or **Available**) and status. |
| **Statements** | Your saved statements by period, as PDFs, plus a **Year-to-date statement (PDF)**. |
| **Tax documents** | **Form 1099-INT information** for each year, as a PDF. |
| **Recent distributions** | Interest and principal paid to you, by date and loan. |
| **Notices** | Messages from your lender, with any attachments. |

### Request a return of funds

1. Choose **Request return of funds**, or expand **Request a return of funds**.
2. Under **From**, choose **All my positions** or one loan.
3. Choose **Full balance**, or **Part of it** and enter the **Amount**.
4. Optionally set **Wanted on or after**.
5. Choose how to **Send it by**: ACH to your account on file, **Check** or **Wire**, and add any **Notes**.
6. Choose **Submit request**.

Positions still in their lock-up period can't be requested until it ends; the page shows the first date you can. Returns depend on each loan's terms and available funds. Your lender reviews the request and emails you when the money is sent. You can **Cancel** a request that's still under review.

![Return of funds](screenshots/investor-portal-funds.png)

### Deposit account

**Deposit account** shows where distributions and returns of capital are sent. With no account on file, you're paid by check.

To change it (if your lender allows it):

1. Expand **Add deposit account** or **Change deposit account**, and enter the **Routing number**, **Account number** (twice) and **Account type**.
2. Enter **Your portal password** to confirm it's you, and tick the authorization.
3. Choose **Submit for approval** (or **Save account**, if your lender applies changes right away).

![Deposit account](screenshots/investor-portal-bank.png)

Usually your lender confirms the change with you before using the new account, and payments keep going to the old one until then. You can **Cancel request** while it's pending. You'll get an email for every change. If you ever get a confirmation you didn't expect, call your lender right away.

## Installing the portal as an app

You can add the portal to your phone's home screen or your computer like an app:

- **iPhone or iPad (Safari):** tap **Share → Add to Home Screen**.
- **Android (Chrome):** tap the menu, then **Add to Home screen** or **Install app**.
- **Chrome or Edge on a computer:** choose **Install** in the address bar.

The app opens your lender's portal. Nothing private is stored on your device: without a connection, it shows an offline page.
