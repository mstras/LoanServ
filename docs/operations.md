# Operations

Running LoanServ in production: the nightly jobs, backups, upgrades and troubleshooting.

- [Nightly jobs](#nightly-jobs)
- [Backup and restore](#backup-and-restore)
- [Protect your keys](#protect-your-keys)
- [Upgrading](#upgrading)
- [Troubleshooting and FAQ](#troubleshooting-and-faq)

## Nightly jobs

When `ENABLE_SCHEDULER=true` (the default), LoanServ runs a job every night at **5 minutes past `DAILY_JOB_HOUR`** (default 2, so 2:05 a.m.) in the server's `TZ`. It works through every active company, one at a time. For each one it:

1. Closes every finished month on loans billed on the average daily balance, and issues the bills.
2. Assesses late charges on loans past their grace period, and emails a past-due notice if **Email a past-due notice when a late charge is assessed** is on.
3. Emails payment reminders the set number of days before the due date (at most one per loan per day), if **Email payment reminders** is on.
4. Emails insurance renewal notices to the borrower and agent before a policy expires (once per expiration date), if that's on.
5. On the chosen day of the month, generates and emails last month's investor statements, if that's on.
6. On the chosen day of the month, generates and emails billing statements, if that's on.

Each loan is handled on its own, so a problem with one loan doesn't stop the rest; failures are logged and listed in the job's entry in the activity ledger. Archived TMO loans are skipped.

**Time zones.** The job starts at the hour in the server's `TZ`, but each company's "today" comes from its own **Time zone for dates and times** setting. If they differ, set `DAILY_JOB_HOUR` so the job runs after midnight in every company's time zone.

**Run it by hand.** Admins can choose **Run nightly job now** on *Settings → Automation & portals* to run it for the current company. Loans also have **Assess late charges now** on their Transactions tab.

**Scheduled backups** are checked every hour, at 20 minutes past.

> [!NOTE]
> Run the scheduler on only one server. If you run a second copy (for testing, or a standby), set `ENABLE_SCHEDULER=false` there, or both servers will send the same emails.

## Backup and restore

There are two kinds of backup, and you want both.

| | Company backup (in the app) | Whole-server backup |
|---|---|---|
| What | One company's data and files: loans, borrowers, investors, payments, settings and history, plus statements, documents, attachments and logos. | Both Docker volumes: every company, user accounts, and the secret key. |
| Not included | User accounts, TMO import files, the server's encryption key. | — |
| Made by | *Settings → Backups*, by hand or on a schedule. | You, with the commands below. |
| Restore | Over the same company, or as a new company, on this or another server, SQLite or PostgreSQL. | Onto the same kind of setup. |

### Company backups

![Backups](screenshots/backups.png)

On *Settings → Backups* (admins):

- **Back up now**, with an optional note.
- **Schedule:** back up automatically daily, weekly or monthly at a chosen hour, and **Keep the last** N scheduled backups. Older scheduled backups are removed once there are more than that. Manual, uploaded and before-restore backups are kept until you delete them.
- **Password protection:** encrypt every new backup (manual, scheduled and before-restore) with a password, using AES-256-GCM with a key derived by scrypt. Anyone with a downloaded copy needs the password to read or restore it. The password must be at least 10 characters.
- **Saved backups:** **Download**, **Restore…** or **Delete** each one.

Backups are written to `LOANSERV_BACKUP_DIR/<company short-name>/` (default `/data/backups/`, inside the data volume). To keep them off the server, mount another disk or a NAS share and set `LOANSERV_BACKUP_DIR`:

```yaml
# docker-compose.yml, under the loanserv service
    volumes:
      - loanserv-data:/data
      - /mnt/nas/loanserv-backups:/backups
```

```ini
# .env
LOANSERV_BACKUP_DIR=/backups
```

> [!WARNING]
> Keep the backup password somewhere safe. A protected backup **can't be restored without it**, and it can't be recovered. Changing or turning off the password doesn't change backups already made.

### Restore a company backup

1. On *Settings → Backups*, choose **Restore…** next to the backup. The page shows what's in it compared with the company now, and warns if it was made on a server with a different encryption key.
2. Choose one:
   - **Replace and restore**: replaces everything in the current company with the backup. Type the company name to confirm. The current data is saved first as a **Before restore** backup, so you can go back. Ask everyone to stop working in the company until it finishes.
   - **Create and restore** (super admins): creates a separate company from the backup and leaves the current one untouched.
3. Enter the **Backup password** if it's protected. A wrong password stops the restore before anything changes.

![Restore a backup](screenshots/restore.png)

### Move a company to another server

1. On the old server, **Back up now** and **Download** the backup.
2. On the new server, open *Settings → Backups* in any company and **Upload** it (`.zip` or `.lsbackup`, up to `MAX_BACKUP_UPLOAD_MB`, default 4 GB). For very large files, copy the file into `LOANSERV_BACKUP_DIR/<short-name>/` on the server instead.
3. Choose **Restore…** → **Create and restore**.

Bank account and tax ID numbers stay encrypted in backups. They can only be read on a server with the same encryption key. The backups page shows the key's fingerprint so you can compare servers. To move them, give the new server the same `SECRET_KEY` / `ENCRYPTION_KEY` as the old one ([below](#protect-your-keys)).

### Whole-server backup

Stop writes for a consistent copy, or run these at a quiet time. With the default compose project name `loanserv`:

```bash
# PostgreSQL: all companies and user accounts
docker compose exec -T db pg_dump -U loanserv loanserv | gzip > loanserv-db-$(date +%F).sql.gz

# Data volume: files, statements, uploads, backups and the generated secret key
docker run --rm -v loanserv_loanserv-data:/d -v "$PWD":/b alpine \
  tar czf /b/loanserv-data-$(date +%F).tgz -C /d .
```

With SQLite, the data volume holds everything, so the second command is all you need.

To restore onto a fresh install (same `docker-compose.yml` and `.env`), restore **before** LoanServ starts for the first time, so it doesn't create a new empty database:

```bash
docker compose up -d db                 # start only PostgreSQL
docker compose create loanserv          # create the app container and its data volume, without starting it
gunzip -c loanserv-db-2026-12-20.sql.gz | docker compose exec -T db psql -U loanserv loanserv
docker run --rm -v loanserv_loanserv-data:/d -v "$PWD":/b alpine \
  sh -c "cd /d && tar xzf /b/loanserv-data-2026-12-20.tgz && chown -R 1000:1000 /d"
docker compose up -d
```

The app runs as user ID 1000, hence the `chown`.

Test a restore on a spare machine before you need it.

## Protect your keys

LoanServ encrypts stored bank account and tax ID numbers with a key:

- If you set `ENCRYPTION_KEY`, that's the key.
- Otherwise it's derived from `SECRET_KEY`.
- If you set neither, `SECRET_KEY` is generated on first start and saved as `/data/.secret_key` in the data volume.

> [!CAUTION]
> **Without the key, stored bank account and tax ID numbers can't be decrypted**, and staff two-factor sign-in stops working. Company backups don't contain it. Keep a copy of `SECRET_KEY` and `ENCRYPTION_KEY` (or of `/data/.secret_key`) somewhere safe, apart from your backups. A password manager or a sealed note in your disaster-recovery file works well.

To manage the keys yourself on an existing install, copy the generated value into `.env` before anything else changes:

```bash
docker compose exec loanserv cat /data/.secret_key
```

Then set `SECRET_KEY=<that value>` in `.env`. Don't change `SECRET_KEY` on an install that has data unless `ENCRYPTION_KEY` is set separately: changing it changes the derived encryption key too. Changing `SECRET_KEY` also signs everyone out.

## Upgrading

1. Read the release notes for anything under "Upgrade notes".
2. Make a backup (company backups, or a whole-server backup).
3. Pull and restart:

   ```bash
   docker compose pull
   docker compose up -d
   ```

New database columns and tables are added automatically on start, for every company. There's no separate migration step.

**Pinning a version.** `ghcr.io/mstras/loanserv:latest` follows the newest release. Images are also tagged with the full version (`1.8.0`) and the minor version (`1.8`). To pin, change the `image:` line in `docker-compose.yml`, for example `ghcr.io/mstras/loanserv:1.8`.

**Update notice.** The sidebar shows **Update available** above the version number when a newer release is published on GitHub. It checks every 6 hours. Turn it off with `LOANSERV_UPDATE_CHECK=false`.

## Troubleshooting and FAQ

### Email isn't being sent

- Both `SMTP_HOST` and `SMTP_FROM` must be set. *Settings → Email* shows "Not configured" otherwise, and the email log shows messages as "skipped".
- Check *Reports → Email log* for the error your mail server returned.
- Port 587 normally needs `SMTP_STARTTLS=true`. Port 465 needs `SMTP_SSL=true`.
- Many providers need an app password or SMTP relay setup rather than your normal password.
- Two-step portal sign-in needs working email. Until SMTP is set up, portals sign in with a password only.
- After fixing it, failed notifications can be retried from the **Notifications** page.

### PDFs look wrong or fail

WeasyPrint makes the PDFs. The Docker image includes everything it needs. On a non-Docker install, install Pango and HarfBuzz (see [Local development](installation.md#local-development-without-docker)).

Logos must be PNG, JPEG, WebP or a self-contained SVG, up to 2 MB. SVG logos that reference other files or websites are refused.

### The bank rejected a NACHA file

- Check every field on *Settings → Payments & ACH* against your bank's setup sheet, especially **Immediate destination**, **Immediate origin** and **Company ID**.
- Ask your bank whether they want **balanced** files (fill in the **Offset** fields) or unbalanced ones (leave them blank).
- Send your bank a test file before going live.
- If you made a file but didn't send it, **Void** it before making another for the same date.

### The TMO import fails

- "mdbtools is not installed": you're running an old image or a non-Docker install without mdbtools.
- "Not a TMO loan-servicing database": the file isn't a TMO company file, or it's damaged.
- "TMO data was already imported": tick **Replace the previous TMO import** (see [Re-importing](tmo-migration.md#re-importing)).
- Uploads fail on large files: copy the file into the imports folder instead ([how](tmo-migration.md#1-get-the-file-into-loanserv)), or raise your reverse proxy's upload limit.
- Read the import's log on its page, or in `/data/files/<short-name>/imports/import_<number>.log`.

### I can't stay signed in, or I'm signed out right away

- With `SECURE_COOKIES=true`, you must use `https://`. Over plain `http://` the sign-in cookie isn't kept.
- Staff are signed out after 60 minutes without activity and after 12 hours in any case (`SESSION_IDLE_MINUTES`, `SESSION_MAX_HOURS`).
- Changing your password, or someone choosing **Sign out everywhere**, signs you out on your other devices.
- If `SECRET_KEY` changed (for example the data volume was recreated), everyone is signed out.

### Locked out of a staff account

- **Lost phone:** sign in with one of your recovery codes, or ask an admin to **Reset two-factor** (see [Staff sign-in](configuration.md#staff-sign-in)).
- **Forgotten password:** a super admin can set a new one on **Users & access**.
- **Nobody can sign in** (for example the only super admin lost their phone): reset from the server's command line. `reset-password` prints a temporary password, and the person chooses a new one when they sign in.

  ```bash
  docker compose exec loanserv python -m app.staff reset-2fa you@example.com
  docker compose exec loanserv python -m app.staff reset-password you@example.com
  ```

Two-factor keys are encrypted with the same key as bank and tax ID numbers. If that key changes (see [Protect your keys](#protect-your-keys)), reset two-factor for your staff.

### "Too many failed sign-in attempts"

Sign-in locks for 15 minutes after 5 wrong passwords for the same email (or many from the same address). Wait, or have an admin reset the password. Behind a proxy on a public address, make sure [client IP addresses](installation.md#client-ip-addresses) are passed through, or everyone shares one address.

### A user gets "Forbidden" or can't save

- **Read-only** users can't save anything.
- Settings, backups, the TMO import, the activity ledger and editing email templates are for **admins** of the company.
- **Companies** and **Users & access** are for **super admins**.

See [Roles and permissions](configuration.md#roles-and-permissions).

### Portal links in emails point to the wrong address

Set `BASE_URL` to the public address, such as `https://loans.yourcompany.com`, and restart. Links already sent keep the old address.

### Bank account or tax ID numbers show as unreadable

The server's encryption key differs from the one they were encrypted with, usually after a restore onto a new server or a lost data volume. Put back the original `SECRET_KEY` / `ENCRYPTION_KEY` (see [Protect your keys](#protect-your-keys)). Without it, re-enter the numbers.

### Where are the logs?

```bash
docker compose logs -f loanserv
```

The nightly job logs a line per company. Everything users change is in the [activity ledger](user-guide.md#activity-ledger).
