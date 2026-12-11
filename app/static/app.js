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
  // "/" jumps to search (unless you're typing somewhere).
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target; if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    var box = document.querySelector(".navsearch input");
    if (box && box.offsetParent !== null) { e.preventDefault(); box.focus(); box.select(); }
    else if (box) { e.preventDefault(); location.href = "/search"; }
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
