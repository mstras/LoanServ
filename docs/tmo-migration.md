# Migrating from The Mortgage Office

LoanServ reads a The Mortgage Office company file (`.TMO`, a Microsoft Access / Jet 4 database) directly, using mdbtools, which is included in the Docker image. Each TMO company file becomes a LoanServ company.

- [How an import works](#how-an-import-works)
- [1. Get the file into LoanServ](#1-get-the-file-into-loanserv)
- [2. Run the import](#2-run-the-import)
- [3. Check the result](#3-check-the-result)
- [4. Bring over attachments](#4-bring-over-attachments)
- [5. Review names](#5-review-names)
- [Re-importing](#re-importing)

## How an import works

The import is an **archive**: every figure matches TMO to the penny because nothing is recalculated.

- Every TMO loan is boarded **frozen** (read-only), at TMO's own balances: principal, unpaid interest, late charges and charges owed.
- All history comes across as read-only records: borrower payments, monthly billing statements, draws and investor funding and transfers, investor distributions (with check numbers), trust-account entries, old NACHA files, properties, insurance, notes, and the index of attachments.
- Borrowers and investors are created, with tax IDs and bank account numbers encrypted.
- TMO timestamps are imported as local time.

An archived loan shows **Archived from The Mortgage Office** at the top. Its history can't be changed, but you **can still add notes and documents**.

![An archived TMO loan](screenshots/tmo-loan.png)

> [!IMPORTANT]
> Archived loans stay read-only: you can't post payments, change terms or add investors on them. Plan your cut-over: keep servicing live loans in TMO until you're ready, and use the archive for history, statements, 1099 figures and reports. For loans you'll service in LoanServ going forward, [board them](user-guide.md#boarding-a-loan) as existing loans transferring in, with their current balances.

**Before you begin:**

- You need to be an **admin** of the company you're importing into. Creating a new company for the import needs a **super admin**.
- Make a [backup](operations.md#backup-and-restore) if the company already has data.

## 1. Get the file into LoanServ

Each company has its own imports folder, `/data/files/<company short-name>/imports/`, so one company's users never see another company's files. The import page shows the exact path.

**Option A: upload it.** On *Settings → Import from TMO*, choose **Upload a .TMO file**. Uploads are limited to 500 MB, and a reverse proxy may have its own limit.

**Option B: copy it onto the server.** This is easier for large files:

```bash
docker compose cp YourCompany.TMO loanserv:/data/files/<short-name>/imports/
```

The file then appears in the list under "…or use a file already in …" on the import page.

## 2. Run the import

### From the web app

1. Pick the company from the sidebar selector, or create a new one on **Companies** and choose **Then import a TMO company file into it**.
2. Open *Settings → Import from TMO*.

   ![TMO import](screenshots/import.png)

3. Upload a file or pick one from the imports folder.
4. Choose **Start import**.

The import runs in the background and its page refreshes with progress. A 400 MB file takes under a minute.

### From the command line

```bash
# into an existing company
docker compose exec loanserv python -m app.importers.tmo \
  /data/files/<short-name>/imports/YourCompany.TMO --company <short-name>

# into a new company
docker compose exec loanserv python -m app.importers.tmo \
  /data/files/default/imports/YourCompany.TMO --create "Your Company LLC"
```

| Option | Meaning |
|---|---|
| `--company SLUG` | Import into the company with this short name. |
| `--create NAME` | Create a new company with this name and import into it. |
| `--replace` | Remove a previous TMO import from that company first. |

With neither `--company` nor `--create`, the import goes into the only company if there's exactly one; otherwise it stops and asks you to choose.

## 3. Check the result

When the import finishes, its page shows what was imported, with links to **View archived loans** and **Paid-off loans**. The log is also saved as `/data/files/<short-name>/imports/import_<number>.log`, and **Import history** on the import page lists every run.

![A finished TMO import](screenshots/tmo-import-result.png)

**Reconciliation check.** The importer adds up each loan's historical draws and principal payments and compares the total with TMO's principal balance. The log reports how many loans match, for example "principal from history matches TMO on 41 of 42 loans". If some don't, the warning says so. The balances shown are always TMO's own figures, so a mismatch usually means TMO's history for that loan is incomplete, not that the balance is wrong. Check those loans in TMO before relying on their history.

**1099 figures.** Interest paid to investors is calculated the same way as TMO's 1099 figures, so imported history produces matching amounts.

The import is recorded in the [activity ledger](user-guide.md#activity-ledger) as one entry with counts per record type.

## 4. Bring over attachments

TMO keeps attached PDFs outside the `.TMO` file. The import indexes them, but links only the files it can find.

1. Copy TMO's attachment folder into the company's `tmo_attachments` folder:

   ```bash
   docker compose cp "/path/to/TMO/Attachments/." loanserv:/data/files/<short-name>/tmo_attachments/
   ```

2. Run the import again with **Replace the previous TMO import** ticked (or `--replace`).

The log reports how many attachments were indexed and how many files were found. Linked files open from each loan's **Documents** tab.

## 5. Review names

TMO stores names as single text fields. LoanServ splits them into first, middle and last name, or a business legal name. Names it can't split, usually one-word names, are listed under **Names to review** on **Borrowers** and **Investors**. Open each one, fix it and save.

## Re-importing

On *Settings → Import from TMO*, tick **Replace the previous TMO import** before **Start import**. It removes the previous TMO import first. Loans you created in LoanServ are untouched.

> [!WARNING]
> Replacing removes everything that came from the earlier import, including notes and documents added to archived loans since then. Imported borrowers and investors are deleted and created again, so their portal access and any edits (such as names you fixed under **Names to review**) are lost. An imported borrower or investor you've since linked to a loan created in LoanServ is kept, and the re-import adds a second copy of them. Back up first.
