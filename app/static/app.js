/* LoanServ page helpers (no dependencies). */
(function () {
  "use strict";
  var uid = 0;
  // Link each field's visible label to its control, so screen readers name it and clicking the label focuses it.
  function labelFields(root) {
    (root || document).querySelectorAll(".field").forEach(function (f) {
      var lab = f.querySelector(":scope > label");
      if (!lab || lab.htmlFor) return;
      var ctl = f.querySelector(":scope > input:not([type=hidden]), :scope > select, :scope > textarea, :scope > div > input:not([type=hidden]), :scope > div > select");
      if (!ctl || lab.contains(ctl)) return;
      if (!ctl.id) ctl.id = "f" + (++uid) + "_" + (ctl.name || "field").replace(/[^\w-]/g, "");
      lab.htmlFor = ctl.id;
    });
  }
  // Row checkboxes in tables: "Select <first cell of the row>"; a header checkbox: "Select all".
  function labelRowChecks(root) {
    (root || document).querySelectorAll("table input[type=checkbox]").forEach(function (c) {
      if (c.labels && c.labels.length || c.getAttribute("aria-label")) return;
      var cell = c.closest("td,th"), row = c.closest("tr");
      if (!row) return;
      if (cell && cell.tagName === "TH") { c.setAttribute("aria-label", "Select all"); return; }
      var name = "";
      row.querySelectorAll("td").forEach(function (td) { if (!name && td !== cell && td.textContent.trim()) name = td.textContent.trim().replace(/\s+/g, " ").slice(0, 60); });
      c.setAttribute("aria-label", "Select " + (name || "row"));
    });
  }
  window.LoanServ = window.LoanServ || {};
  window.LoanServ.labelFields = labelFields;
  window.LoanServ.csrfToken = function () {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? (m.getAttribute("content") || "") : "";
  };
  // A form sent back with problems: refill what was typed and show each message under its field.
  function applyFormState() {
    var tag = document.getElementById("form-state");
    if (!tag) return;
    var st; try { st = JSON.parse(tag.textContent); } catch (e) { return; }
    var errs = st.errors || {}, vals = st.values || {}, names = Object.keys(errs).filter(Boolean);
    var form = null;
    names.some(function (n) { var el = document.querySelector('form [name="' + CSS.escape(n) + '"]'); if (el) { form = el.form; return true; } });
    if (!form) Object.keys(vals).some(function (n) { var el = document.querySelector('form:not([method=get]) [name="' + CSS.escape(n) + '"]:not([type=hidden])'); if (el) { form = el.form; return true; } });
    if (!form) return;
    Object.keys(vals).forEach(function (n) {
      var els = form.querySelectorAll('[name="' + CSS.escape(n) + '"]'), v = vals[n];
      els.forEach(function (el) {
        if (el.type === "hidden" || el.type === "file" || el.type === "submit") return;
        if (el.type === "checkbox" || el.type === "radio") el.checked = v.indexOf(el.value) >= 0;
        else el.value = v[v.length - 1];
        el.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
    // a ticked checkbox that came back unticked: browsers don't send unticked boxes at all
    form.querySelectorAll("input[type=checkbox][name]").forEach(function (c) { if (!(c.name in vals) && Object.keys(vals).length) c.checked = false; });
    var first = null;
    names.forEach(function (n) {
      var el = form.querySelector('[name="' + CSS.escape(n) + '"]:not([type=hidden])');
      if (!el) return;
      el.setAttribute("aria-invalid", "true");
      var msg = document.createElement("div");
      msg.className = "field-error"; msg.id = "err_" + (el.id || n).replace(/[^\w-]/g, "");
      msg.textContent = errs[n];
      var anchor = (el.type === "checkbox" || el.type === "radio") ? (el.closest("label") || el) : el;
      anchor.insertAdjacentElement("afterend", msg);
      el.setAttribute("aria-describedby", ((el.getAttribute("aria-describedby") || "") + " " + msg.id).trim());
      var box = el.closest(".field"); if (box) box.classList.add("has-error");
      if (!first) first = el;
    });
    if (first) { first.focus({ preventScroll: true }); first.scrollIntoView({ block: "center" }); }
  }
  // In-page confirmation for forms and buttons with data-confirm (instead of the browser's pop-up).
  var dlg = null;
  function confirmBox(message, okLabel, danger, onlyOk) {
    return new Promise(function (resolve) {
      if (!dlg) {
        dlg = document.createElement("dialog");
        dlg.className = "confirm";
        dlg.setAttribute("aria-labelledby", "confirm-msg");
        dlg.innerHTML = '<form method="dialog"><p id="confirm-msg"></p><div class="actions"><button value="cancel" class="btn secondary" type="submit">Cancel</button><button value="ok" class="btn" type="submit">OK</button></div></form>';
        document.body.appendChild(dlg);
      }
      var ok = dlg.querySelector('button[value=ok]'), cancel = dlg.querySelector('button[value=cancel]');
      dlg.querySelector("#confirm-msg").textContent = message;
      ok.textContent = onlyOk ? "OK" : (okLabel || "Continue");
      ok.classList.toggle("danger-solid", !!danger);
      cancel.hidden = !!onlyOk;
      dlg.returnValue = "";
      dlg.onclose = function () { resolve(dlg.returnValue === "ok" && !onlyOk); };
      dlg.showModal();
      (danger ? cancel : ok).focus();
    });
  }
  window.LoanServ.confirm = confirmBox;
  document.addEventListener("submit", function (e) {
    var form = e.target, btn = e.submitter;
    var src = (btn && btn.hasAttribute("data-confirm")) ? btn : (form.hasAttribute("data-confirm") ? form : null);
    if (!src || form.dataset.confirmed === "1") return;
    e.preventDefault();
    var msg = src.getAttribute("data-confirm"), countSel = src.getAttribute("data-confirm-count");
    if (countSel) {
      var n = document.querySelectorAll(countSel).length;
      if (!n) { confirmBox(src.getAttribute("data-confirm-none") || "Choose at least one first.", "", false, true); return; }
      msg = msg.replace("{n}", n).replace("{s}", n === 1 ? "" : "s");
    }
    confirmBox(msg, src.getAttribute("data-confirm-ok"), src.hasAttribute("data-danger")).then(function (yes) {
      if (!yes) return;
      form.dataset.confirmed = "1";
      if (btn && btn.name) { var h = document.createElement("input"); h.type = "hidden"; h.name = btn.name; h.value = btn.value; form.appendChild(h); }
      form.submit();
    });
  }, true);
  // "/" and Cmd/Ctrl+K open the instant Command Palette (with graceful fallback to /search).
  var cmdDlg = null, cmdTimer = null, cmdIdx = -1;
  var IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");
  var CMD_KEY = IS_MAC ? "⌘K" : "Ctrl K";
  var ALL_ACTIONS = [
    { label: "Board a new loan", sub: "Loans", url: "/loans/new", roles: ["admin", "staff"] },
    { label: "Build an ACH file", sub: "Money movement", url: "/ach" },
    { label: "Investor distributions", sub: "Investors", url: "/ach/distributions" },
    { label: "Reports and tax forms", sub: "Insights", url: "/reports" },
    { label: "Open requests", sub: "Requests", url: "/requests" },
    { label: "Company settings", sub: "Administration", url: "/settings", roles: ["admin"] }
  ];
  // Only offer what this person is allowed to do.
  function quickActions() {
    var f = document.querySelector(".navsearch");
    var role = f ? f.getAttribute("data-role") || "" : "";
    return ALL_ACTIONS.filter(function (a) { return !a.roles || a.roles.indexOf(role) >= 0; });
  }
  document.querySelectorAll("kbd.cmdkey").forEach(function (k) { k.textContent = CMD_KEY; });
  function escHtml(s) {
    return String(s || "").replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c];
    });
  }
  function cmdItems() { return cmdDlg ? Array.prototype.slice.call(cmdDlg.querySelectorAll(".cmditem")) : []; }
  function cmdHighlight(idx) {
    var items = cmdItems();
    if (!items.length) { cmdIdx = -1; return; }
    cmdIdx = (idx + items.length) % items.length;
    items.forEach(function (el, i) { el.classList.toggle("sel", i === cmdIdx); });
    items[cmdIdx].scrollIntoView({ block: "nearest" });
  }
  function renderCmdResults(q, data) {
    var body = cmdDlg.querySelector(".cmdbody");
    if (!q) {
      body.innerHTML = '<div class="cmdgrp">Quick actions</div>' + quickActions().map(function (a) {
        return '<a class="cmditem" href="' + a.url + '"><span>' + escHtml(a.label) + '</span><span class="cm-sub">' + escHtml(a.sub) + '</span></a>';
      }).join("");
      cmdHighlight(0);
      return;
    }
    var html = "";
    if (data.loans && data.loans.length) {
      html += '<div class="cmdgrp">Loans</div>' + data.loans.map(function (l) {
        return '<a class="cmditem" href="' + escHtml(l.url) + '"><span><b>' + escHtml(l.loan_number) + '</b> · ' + escHtml(l.borrower) + '</span><span class="cm-sub">' + escHtml(l.balance) + '</span></a>';
      }).join("");
    }
    if (data.borrowers && data.borrowers.length) {
      html += '<div class="cmdgrp">Borrowers</div>' + data.borrowers.map(function (b) {
        return '<a class="cmditem" href="' + escHtml(b.url) + '"><span>' + escHtml(b.name) + '</span><span class="cm-sub">' + escHtml(b.email || "Borrower") + '</span></a>';
      }).join("");
    }
    if (data.investors && data.investors.length) {
      html += '<div class="cmdgrp">Investors</div>' + data.investors.map(function (i) {
        return '<a class="cmditem" href="' + escHtml(i.url) + '"><span>' + escHtml(i.name) + '</span><span class="cm-sub">' + escHtml(i.email || "Investor") + '</span></a>';
      }).join("");
    }
    if (!html) {
      html = '<div class="cmdempty">Nothing matches “' + escHtml(q) + '”. Press Enter to search everything.</div>';
    }
    html += '<a class="cmditem" href="/search?q=' + encodeURIComponent(q) + '"><span>All results for “' + escHtml(q) + '”</span><span class="cm-sub">Enter</span></a>';
    body.innerHTML = html;
    cmdHighlight(0);
  }
  function openCmdPalette(initial) {
    if (!document.querySelector(".navsearch")) return;
    if (!cmdDlg) {
      cmdDlg = document.createElement("dialog");
      cmdDlg.className = "cmdmodal";
      cmdDlg.setAttribute("aria-label", "Quick search");
      cmdDlg.innerHTML =
        '<div class="cmdhead"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>' +
        '<input type="search" placeholder="Search loans, borrowers, investors, or jump…" autocomplete="off" aria-label="Quick search">' +
        '<kbd>Esc</kbd></div><div class="cmdbody"></div>' +
        '<div class="cmdfoot"><span>↑↓ to move · Enter to open</span><span>' + CMD_KEY + ' or / from anywhere</span></div>';
      document.body.appendChild(cmdDlg);
      var inp = cmdDlg.querySelector("input");
      cmdDlg.addEventListener("click", function (ev) { if (ev.target === cmdDlg) cmdDlg.close(); });
      inp.addEventListener("input", function () {
        var q = inp.value.trim();
        clearTimeout(cmdTimer);
        if (!q) { renderCmdResults("", {}); return; }
        cmdTimer = setTimeout(function () {
          fetch("/search?format=json&q=" + encodeURIComponent(q), { credentials: "same-origin" })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (d) { if (d && inp.value.trim() === q) renderCmdResults(q, d); })
            .catch(function () {});
        }, 120);
      });
      inp.addEventListener("keydown", function (ev) {
        if (ev.key === "ArrowDown") { ev.preventDefault(); cmdHighlight(cmdIdx + 1); }
        else if (ev.key === "ArrowUp") { ev.preventDefault(); cmdHighlight(cmdIdx - 1); }
        else if (ev.key === "Enter") {
          var items = cmdItems();
          if (items.length && cmdIdx >= 0 && items[cmdIdx]) { ev.preventDefault(); location.href = items[cmdIdx].getAttribute("href"); }
          else if (inp.value.trim()) { ev.preventDefault(); location.href = "/search?q=" + encodeURIComponent(inp.value.trim()); }
        }
      });
    }
    var input = cmdDlg.querySelector("input");
    input.value = initial || "";
    renderCmdResults("", {});
    if (!cmdDlg.open) cmdDlg.showModal();
    input.focus();
    if (initial) input.dispatchEvent(new Event("input"));
  }
  document.addEventListener("keydown", function (e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      if (document.querySelector(".navsearch")) { e.preventDefault(); openCmdPalette(""); }
      return;
    }
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target; if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    if (document.querySelector(".navsearch")) { e.preventDefault(); openCmdPalette(""); }
  });
  document.addEventListener("click", function (e) {
    // Click on sidebar search input opens the instant command palette (desktop).
    var navInp = e.target.closest && e.target.closest(".navsearch input");
    if (navInp && window.innerWidth > 820 && !document.body.classList.contains("navopen")) {
      e.preventDefault();
      openCmdPalette(navInp.value || "");
      return;
    }
    // Quick-fill payment chips on Loan Overview.
    var chip = e.target.closest && e.target.closest("[data-fill-amount]");
    if (chip) {
      var form = chip.closest("form");
      var amt = form && form.querySelector('input[name="amount"]');
      if (amt) {
        amt.value = chip.getAttribute("data-fill-amount") || "";
        amt.focus();
        var payoffBox = form.querySelector('input[name="is_payoff"]');
        if (payoffBox) payoffBox.checked = chip.getAttribute("data-fill-payoff") === "1";
        chip.parentElement.querySelectorAll("[data-fill-amount]").forEach(function (c) { c.classList.toggle("active", c === chip); });
      }
      return;
    }
    // Dashboard interactive aging bucket filter.
    var bbtn = e.target.closest && e.target.closest("[data-aging-bucket]");
    if (bbtn) {
      var bucket = bbtn.getAttribute("data-aging-bucket");
      var active = bbtn.classList.contains("active");
      document.querySelectorAll("[data-aging-bucket]").forEach(function (b) { b.classList.remove("active"); });
      var target = active ? "" : bucket;
      if (target) bbtn.classList.add("active");
      var rows = document.querySelectorAll("[data-dq-row]");
      var badge = document.getElementById("dq-filter-badge");
      if (target === "Current") {
        location.href = "/loans?status=active";
        return;
      }
      var shown = 0;
      rows.forEach(function (tr) {
        var match = !target || tr.getAttribute("data-dq-row") === target;
        tr.hidden = !match;
        if (match) shown++;
      });
      var emptyRow = document.getElementById("dq-filter-empty");
      if (emptyRow) emptyRow.hidden = shown > 0 || !rows.length;
      if (badge) {
        badge.textContent = target ? ("Filtered: " + target + " days") : "";
        badge.hidden = !target;
      }
      return;
    }
    // Borrower/Investor portal CTA buttons that open & scroll to a <details> section.
    var openTarget = e.target.closest && e.target.closest("[data-open-details]");
    if (openTarget) {
      var el = document.getElementById(openTarget.getAttribute("data-open-details"));
      if (el) {
        e.preventDefault();
        if (el.tagName === "DETAILS") el.open = true;
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        var firstInp = el.querySelector("input:not([type=hidden]), select");
        if (firstInp) setTimeout(function () { firstInp.focus({ preventScroll: true }); }, 250);
      }
      return;
    }
  });
  // Light, dark, or match the device. Kept per browser.
  var media = window.matchMedia ? matchMedia("(prefers-color-scheme: dark)") : null;
  function themeChoice() { try { return localStorage.getItem("ls-theme") || "auto"; } catch (e) { return "auto"; } }
  function applyTheme() {
    var t = themeChoice();
    document.documentElement.dataset.theme = t === "auto" ? (media && media.matches ? "dark" : "light") : t;
    document.querySelectorAll("[data-theme-set]").forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.getAttribute("data-theme-set") === t));
    });
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-theme-set]");
    if (!b) return;
    try { localStorage.setItem("ls-theme", b.getAttribute("data-theme-set")); } catch (err) { /* private mode */ }
    applyTheme();
  });
  if (media && media.addEventListener) media.addEventListener("change", function () { if (themeChoice() === "auto") applyTheme(); });
  // Tables that scroll inside their box can be scrolled from the keyboard.
  function focusableScrollers() {
    document.querySelectorAll(".tablewrap").forEach(function (w) {
      var scrolls = w.scrollHeight > w.clientHeight + 1 || w.scrollWidth > w.clientWidth + 1;
      if (scrolls && !w.hasAttribute("tabindex")) {
        w.tabIndex = 0;
        w.setAttribute("role", "region");
        var h = w.previousElementSibling;
        w.setAttribute("aria-label", h && /^H[1-3]$/.test(h.tagName) ? h.textContent.trim() : "Table");
      }
    });
  }
  function init() { labelFields(); labelRowChecks(); applyFormState(); applyTheme(); focusableScrollers(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
