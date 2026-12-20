"""Capture the README screenshots from the demo data.

    DATA_DIR=/tmp/demo python scripts/seed_demo.py && DATA_DIR=/tmp/demo python scripts/seed_demo.py "Seaside Bridge Lending" --with-tmo
    DATA_DIR=/tmp/demo ENABLE_SCHEDULER=true LOANSERV_BACKUP_DIR=/backups uvicorn app.main:app --port 8811 &
    python scripts/screenshots.py [http://127.0.0.1:8811]

Needs Playwright (pip install playwright && playwright install chromium) and pdftoppm (poppler-utils).
"""
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8811").rstrip("/")
OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"
W, H = 1440, 960


def sign_in(page, path, email, password):
    page.goto(BASE + path)
    page.fill("input[name=email]", email)
    page.fill("input[name=password]", password)
    page.click("button")
    page.wait_for_load_state()


def shot(page, name, url=None, full=False, before=None):
    if url:
        page.goto(BASE + url)
        page.wait_for_load_state()
    if before:
        before(page)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("  ", name)


def pdf_shot(page, name, url):
    body = page.request.get(BASE + url).body()
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "f.pdf"
        pdf.write_bytes(body)
        subprocess.run(["pdftoppm", "-png", "-r", "92", "-f", "1", "-l", "1", "-singlefile", str(pdf),
                        str(OUT / name)], check=True)
    print("  ", name)


def link(page, url, selector):
    page.goto(BASE + url)
    return page.locator(selector).first.get_attribute("href")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        br = p.chromium.launch()
        s = br.new_page(viewport={"width": W, "height": H})
        sign_in(s, "/login", "demo@example.com", "demo")
        # make sure the Harborline company is selected
        s.goto(BASE + "/")
        print("staff")
        shot(s, "dashboard", "/")
        shot(s, "loans", "/loans")
        shot(s, "loan-overview", "/loans/1")
        s.goto(BASE + "/loans/4")  # the review step before a past-due payment is posted (nothing is saved)
        if not s.input_value("form[action$='/payment/preview'] input[name=amount]"):
            s.fill("form[action$='/payment/preview'] input[name=amount]", "1080.63")
        s.click("text=Review payment")
        s.wait_for_load_state()
        shot(s, "payment-review")
        s.goto(BASE + "/loans")  # Ctrl K quick search
        s.keyboard.press("Control+k")
        s.wait_for_selector(".cmdmodal input")
        s.keyboard.type("maple")
        s.wait_for_timeout(800)
        shot(s, "quick-search")
        s.keyboard.press("Escape")
        shot(s, "billing", "/loans/1?tab=billing")
        shot(s, "draws", "/loans/1?tab=draws")
        shot(s, "investors", "/loans/1?tab=investors")
        shot(s, "loan-ach", "/loans/1?tab=ach")
        shot(s, "loan-escrow", "/loans/9?tab=escrow")
        shot(s, "loan-statements", "/loans/1?tab=statements")
        shot(s, "payoff-quote", "/loans/1/payoff")
        shot(s, "search", "/search?q=maple")
        s.goto(BASE + "/loans/1?tab=documents")  # a few loan documents to show
        pdf = b"%PDF-1.4\n%%EOF"
        for names, share in [([("Promissory Note - signed.pdf", 900), ("ALTA settlement statement.pdf", 1200),
                                ("Lenders title policy.pdf", 2500), ("Hazard insurance binder.pdf", 300)], None),
                              ([("Appraisal 2026.pdf", 90000)], "share_investors"),
                              ([("Recorded Deed of Trust.pdf", 4000)], "share_borrower")]:
            s.set_input_files("#docfiles", [{"name": n, "mimeType": "application/pdf", "buffer": pdf * k}
                                            for n, k in names])
            if share:
                s.check(f"#docform input[name={share}]")
            s.click("#docform button")
            s.wait_for_load_state()
        shot(s, "loan-documents", "/loans/1?tab=documents")
        shot(s, "distributions", "/ach/distributions")
        shot(s, "ach-file", link(s, "/ach", "a[href^='/ach/batches/']"))
        shot(s, "trust", "/trust")
        shot(s, "borrowers", "/borrowers")
        shot(s, "borrower-form", "/borrowers/1")
        shot(s, "requests", "/requests")
        shot(s, "payoff-request", link(s, "/requests", "td a[href^='/requests/']:has-text('Payoff')"))
        shot(s, "notifications", "/notifications")
        shot(s, "deposit-notices", link(s, "/notifications", "tr:has(.badge:has-text('deposit notice')) a[href^='/notifications/']"))
        shot(s, "compose", "/notifications/new?audience=investor")
        shot(s, "email-templates", "/notifications/templates")
        shot(s, "template-editor", "/notifications/templates/auto/deposit_notice")
        shot(s, "investor-statements", "/investors/statements")
        shot(s, "import", "/settings/import")
        s.goto(BASE + "/settings/backups")  # a schedule and a backup to show
        s.select_option("#backup_schedule", "weekly")
        s.select_option("#backup_hour", "2")
        s.click("text=Save schedule")
        s.wait_for_load_state()
        s.fill("#note", "Before year-end close")
        s.click("form[action='/settings/backups/create'] button")
        s.wait_for_selector("text=finished", timeout=60000)
        shot(s, "backups", "/settings/backups")
        shot(s, "restore", link(s, "/settings/backups", "a[href$='/restore']"))
        shot(s, "settings", "/settings")
        shot(s, "settings-automation", "/settings?section=automation")
        shot(s, "companies", "/admin/companies")
        shot(s, "users", "/admin/users")
        shot(s, "account", "/account")
        shot(s, "activity", "/activity", before=lambda pg: pg.locator(".lentry details summary").first.click())
        shot(s, "activity-entry", link(s, "/activity", ".lentry:has(details):has(a:has-text('Open loan')) a.lmore"))
        s.evaluate("localStorage.setItem('ls-theme', 'dark')")
        shot(s, "dark-mode", "/")
        s.evaluate("localStorage.setItem('ls-theme', 'light')")
        pdf_shot(s, "statement", link(s, "/loans/1?tab=statements", "a[href$='.pdf'][href*='/statements/']"))
        pdf_shot(s, "investor-statement", "/investors/2/statement.pdf")
        pdf_shot(s, "payoff-letter", "/loans/1/payoff.pdf")

        print("phone")
        m = br.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
        sign_in(m, "/login", "demo@example.com", "demo")
        shot(m, "phone-loans", "/loans")
        shot(m, "phone-loan", "/loans/1")

        print("borrower portal")
        b = br.new_page(viewport={"width": W, "height": H})
        shot(b, "portal-signin", "/portal/login?c=default")
        sign_in(b, "/portal/login?c=default", "ap@maple.example", "demo")
        shot(b, "portal", "/portal")
        shot(b, "portal-requests", "/portal", before=lambda pg: (
            pg.locator("summary:has-text('Request a payoff statement')").first.click()
            if pg.locator("summary:has-text('Request a payoff statement')").count() else None,
            pg.locator("#requests").evaluate("e => e.scrollIntoView({block: 'start'})")))
        shot(b, "portal-bank", "/portal", before=lambda pg: (
            pg.locator("summary:has-text('Add a bank account')").click()
            if pg.locator("details:has(> summary:has-text('Add a bank account'))").get_attribute("open") is None else None,
            pg.locator("#bank").evaluate("e => e.scrollIntoView({block: 'start'})")))

        print("investor portal")
        i = br.new_page(viewport={"width": W, "height": 1100})
        sign_in(i, "/investor/login?c=default", "coastal@example.com", "demo")
        shot(i, "investor-portal", "/investor")
        shot(i, "investor-portal-funds", "/investor", before=lambda pg: (
            pg.locator("summary:has-text('Request a return of funds')").click(),
            pg.locator("#requests").evaluate("e => e.scrollIntoView({block: 'start'})")))
        shot(i, "investor-portal-bank", "/investor", before=lambda pg: (
            pg.locator("#bank + .card summary").click(),
            pg.locator("#bank").evaluate("e => e.scrollIntoView({block: 'start'})")))

        print("TMO import (the second company)")
        t = br.new_page(viewport={"width": W, "height": H})
        sign_in(t, "/login", "demo@example.com", "demo")
        t.goto(BASE + "/")
        with t.expect_navigation():
            t.select_option("form[action='/switch-company'] select", label="Seaside Bridge Lending")
        shot(t, "tmo-import-result", link(t, "/settings/import", "a[href^='/settings/import/']"))
        shot(t, "tmo-loan", link(t, "/loans?status=archived", "td a[href^='/loans/']"))
        with t.expect_navigation():
            t.select_option("form[action='/switch-company'] select", label="Harborline Capital LLC")  # back to the first
        br.close()


if __name__ == "__main__":
    main()
