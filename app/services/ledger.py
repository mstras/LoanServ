"""The activity ledger: every change to a company's data, who made it and when.

A hook on each company database session sees every record created, edited or deleted when it's saved,
and writes one ledger entry (ActivityEvent) with the field-by-field changes (ActivityChange) in the same
transaction — so if the change is rolled back, so is its entry, and nothing is saved without one.

Each entry stores the hash of the entry before it, and its own hash covers all of its content. Editing,
inserting or deleting an entry afterwards breaks the chain, which `verify()` reports. (Someone with direct
database access could rewrite the whole chain; note the head hash somewhere else to guard against that.)

Passwords, sign-in tokens and encrypted bank and tax numbers are never written: only that they changed.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import event, inspect, insert, select, text

GENESIS = "0" * 64
HIDDEN = "(hidden)"
_SECRET_COL = re.compile(r"(_enc|_hash|_token|password|secret)$")
_SECRET_SETTING = re.compile(r"pass|secret|token|_enc$|key$", re.I)
_SKIP_TABLES = {"activity_events", "activity_changes", "audit_log"}

# What each table is called on the Activity page.
NAMES = {
    "loans": "Loan", "borrowers": "Borrower", "investors": "Investor", "transactions": "Transaction",
    "escrow_items": "Escrow item", "ach_authorizations": "ACH authorization", "ach_batches": "ACH file",
    "ach_entries": "ACH entry", "statements": "Statement", "participations": "Participation",
    "distributions": "Distribution", "email_log": "Email", "funding_events": "Funding event",
    "budget_lines": "Budget line", "draw_requests": "Draw request", "draw_allocations": "Draw allocation",
    "billing_cycles": "Billing cycle", "properties": "Property", "insurance_policies": "Insurance policy",
    "trust_accounts": "Trust account", "trust_entries": "Trust entry", "loan_notes": "Note",
    "documents": "Document", "loan_documents": "Document", "import_runs": "Import", "settings": "Setting",
    "investor_statements": "Investor statement", "notification_templates": "Email template",
    "notifications": "Notification", "notification_recipients": "Notification recipient",
    "service_requests": "Request", "portal_bank_accounts": "Bank account",
}


def entity_name(table: str) -> str:
    return NAMES.get(table) or table.replace("_", " ").rstrip("s").capitalize()


@dataclass
class Actor:
    name: str = "System"
    kind: str = "system"  # staff | borrower | investor | visitor | system
    id: str = ""
    ip: str = ""
    device: str = ""
    request: str = ""
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    bulk: bool = False  # imports: record counts per table instead of every row (see finish_bulk)
    counts: dict = field(default_factory=dict)


_actor: ContextVar[Actor | None] = ContextVar("ledger_actor", default=None)
_suppressed: ContextVar[bool] = ContextVar("ledger_suppressed", default=False)


@contextmanager
def suppress():
    """Temporarily suppress ledger recording for read-only previews that flush inside a rolled-back savepoint."""
    token = _suppressed.set(True)
    try:
        yield
    finally:
        _suppressed.reset(token)


def current() -> Actor:
    a = _actor.get()
    if a is None:
        a = Actor()
        _actor.set(a)
    return a


def set_actor(actor: Actor):
    return _actor.set(actor)


@contextmanager
def acting_as(name: str, kind: str = "system", id: str = "", bulk: bool = False, request: str = ""):
    """For work outside a web request (scheduled jobs, background threads): who the changes belong to."""
    parent = _actor.get()
    a = Actor(name=name, kind=kind, id=str(id or ""), bulk=bulk, request=request,
              ip=parent.ip if parent else "", device=parent.device if parent else "")
    token = _actor.set(a)
    try:
        yield a
    finally:
        _actor.reset(token)


def _is_trusted_proxy(host: str) -> bool:
    if not host or host == "testclient":
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _client_ip(request) -> str:
    peer = request.client.host if request.client else ""
    if _is_trusted_proxy(peer):
        hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
        if hops:
            # Prefer rightmost public hop (added by our reverse proxy) over spoofable leftmost values.
            for h in reversed(hops):
                try:
                    ip = ipaddress.ip_address(h)
                    if not (ip.is_loopback or ip.is_private):
                        return h
                except ValueError:
                    continue
            return hops[-1]
    return peer


def from_request(request, user_email: str = "", user_id=None, user_name: str = "") -> Actor:
    """The actor for a web request: the signed-in staff user, or the portal borrower/investor."""
    path = request.url.path
    ip = _client_ip(request)
    a = Actor(ip=ip[:64], device=(request.headers.get("user-agent") or "")[:300],
              request=f"{request.method} {path}"[:300])
    sess = request.session if "session" in request.scope else {}
    if path == "/portal" or path.startswith("/portal/"):
        bid = sess.get("borrower_id")
        a.kind, a.id, a.name = ("borrower", str(bid), "") if bid else ("visitor", "", "Borrower portal visitor")
    elif path == "/investor" or path.startswith("/investor/"):
        iid = sess.get("investor_id")
        a.kind, a.id, a.name = ("investor", str(iid), "") if iid else ("visitor", "", "Investor portal visitor")
    elif user_email:
        a.kind, a.id, a.name = "staff", str(user_id or ""), user_email
    else:
        a.kind, a.name = "visitor", "Visitor"
    return a


def attach(maker):
    """Called once per company sessionmaker."""
    event.listen(maker, "after_flush", _after_flush)


# --- capture ---

def _plain(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "(file data)"
    if isinstance(v, (bool, int, float)):
        return v
    s = str(v)
    return s if len(s) <= 1000 else s[:1000] + "…"


def _secret(table: str, key: str, obj) -> bool:
    if _SECRET_COL.search(key):
        return True
    if table == "ach_batches" and key == "content":
        return True
    if table == "email_log" and key == "subject" and (getattr(obj, "kind", "") or "").endswith("_login_code"):
        return True
    if table == "notification_recipients" and key == "body":
        body = getattr(obj, "body", "") or ""
        if "/invite/" in body:
            return True
    return table == "settings" and key == "value" and bool(_SECRET_SETTING.search(getattr(obj, "key", "") or ""))


def _label(table: str, obj) -> str:
    g = lambda k: getattr(obj, k, None)  # noqa: E731
    if table == "loans":
        return f"Loan {g('loan_number')}"
    if table == "settings":
        return f"Setting {g('key')}"
    if table == "transactions":
        t = (g("type") or "").replace("_", " ")
        amt = g("amount")
        d = g("effective_date")
        return f"{t.capitalize()} {('$' + format(amt, ',.2f')) if amt is not None else ''}" \
               f"{(' on ' + d.strftime('%m/%d/%Y')) if d else ''}".strip()
    for k in ("name", "file_name", "title", "subject", "address", "street", "payee", "description", "label"):
        v = g(k)
        if isinstance(v, str) and v.strip():
            return f"{entity_name(table)} {v.strip()[:120]}"
    return f"{entity_name(table)} #{_pk(obj)}"


def _pk(obj) -> str:
    st = inspect(obj)
    ident = st.identity or st.mapper.primary_key_from_instance(obj)
    return ",".join(str(x) for x in ident if x is not None) if ident else ""


def _loan_of(table: str, obj):
    if table == "loans":
        return getattr(obj, "id", None)
    v = getattr(obj, "loan_id", None)
    return v if isinstance(v, int) else None


def _fields(table: str, obj, op: str) -> dict:
    out = {}
    state = inspect(obj)
    for prop in state.mapper.column_attrs:
        key = prop.key
        secret = _secret(table, key, obj)
        if op == "update":
            hist = state.attrs[key].history
            if not hist.has_changes():
                continue
            old = _plain(hist.deleted[0]) if hist.deleted else None
            new = _plain(hist.added[0]) if hist.added else None
            if old == new or (old in (None, "") and new in (None, "")):
                continue
            out[key] = [HIDDEN, "(changed)"] if secret else [old, new]
        else:
            v = _plain(getattr(obj, key, None))
            if v is None or v == "":
                continue
            v = HIDDEN if secret else v
            out[key] = [None, v] if op == "create" else [v, None]
    return out


ACTIONS = {
    "ach.auth_add": "ACH authorization added", "ach.auth_toggle": "ACH authorization turned on or off",
    "ach.capital_cancel": "Return of capital removed from ACH", "ach.download": "NACHA file downloaded",
    "ach.entry_cancel": "ACH entry canceled", "ach.return": "ACH return recorded", "ach.settle": "ACH file settled",
    "backup.create": "Backup made", "backup.delete": "Backup deleted", "backup.download": "Backup downloaded",
    "backup.password": "Backup password changed", "backup.restore": "Backup restored",
    "backup.schedule": "Backup schedule changed", "backup.upload": "Backup uploaded",
    "borrower.save": "Borrower saved", "budget.add": "Budget line added", "document.delete": "Document deleted",
    "document.edit": "Document edited", "document.notify": "Document notice emailed",
    "document.share": "Document sharing changed", "document.upload": "Documents uploaded",
    "draw.fund": "Draw funded", "draw.request": "Draw requested", "escrow.disburse": "Escrow disbursed",
    "escrow.item_add": "Escrow item added", "escrow.item_delete": "Escrow item deleted",
    "import.tmo": "TMO import started", "insurance.save": "Insurance policy saved",
    "investor.bank_change": "Investor bank change approved",
    "investor.bank_change_rejected": "Investor bank change rejected",
    "investor.bank_change_requested": "Investor bank change requested",
    "investor.paid_manual": "Distributions marked paid", "investor.save": "Investor saved",
    "investor_statements.run": "Investor statements run", "jobs.daily": "Nightly job ran",
    "loan.board": "Loan boarded", "loan.edit": "Loan terms edited", "participation.add": "Participation added",
    "participation.delete": "Participation removed", "participation.end": "Participation ended", "participation.lockup": "Participation lock-up changed",
    "participation.transfer": "Participation transferred", "payment.post": "Payment posted",
    "portal.bank_add": "Portal bank account added", "portal.bank_remove": "Portal bank account removed",
    "portal.bulk_invite": "Portal invites sent", "portal.document": "Portal document opened",
    "portal.login": "Portal sign-in", "portal.login_failed": "Portal sign-in failed",
    "portal.password_set": "Portal password set", "portal.payment_request": "Portal payment scheduled",
    "portal.reset_requested": "Portal password reset requested", "property.add": "Property added",
    "property.delete": "Property deleted", "report.1098_csv": "1098 CSV downloaded",
    "report.1099_csv": "1099 CSV downloaded", "report.1099_pdf": "1099 PDF opened",
    "ach.debit_batch": "NACHA debit file made", "ach.credit_batch": "NACHA credit file made",
    "settings.user_save": "User access changed", "settings.user_remove": "User access removed",
    "staff.2fa_off": "Two-factor sign-in turned off", "staff.2fa_on": "Two-factor sign-in turned on",
    "staff.2fa_required": "Two-factor required for all staff", "staff.2fa_reset": "Two-factor sign-in reset",
    "staff.code_failed": "Wrong two-factor code", "staff.confirm_failed": "Failed to confirm their password",
    "staff.login": "Staff sign-in", "staff.login_failed": "Staff sign-in failed",
    "staff.password_changed": "Staff password changed", "staff.recovery_codes": "New recovery codes made",
    "staff.sign_out_everywhere": "Signed out everywhere", "staff.user_saved": "User saved", "request.cancelled": "Request canceled",
    "request.capital_return": "Return of funds requested", "request.capital_returned": "Funds returned",
    "request.declined": "Request declined", "request.payoff": "Payoff requested",
    "request.payoff_sent": "Payoff statement sent", "settings.late_charge_share": "Late charge share changed",
    "settings.logo": "Logo changed", "settings.save": "Settings saved", "statement.generate": "Statement created",
    "statement.print": "Statements printed", "statement.run": "Statements run", "template.delete": "Template deleted",
    "template.reset": "Template reset to default", "template.save": "Template saved",
    "trust.account_save": "Trust account saved", "trust.clear": "Trust entries cleared",
    "trust.entry": "Trust entry recorded", "trust.statement": "Trust statement",
    "txn.reverse": "Transaction reversed",
}


def _humanize(action: str) -> str:
    return ACTIONS.get(action) or action.replace(".", " ").replace("_", " ").strip().capitalize()


def _after_flush(session, flush_context):
    if _suppressed.get() or session.info.get("ledger_off"):
        return
    actor = current()
    changes: list[dict] = []
    actions: list[str] = []
    action_loans: list[int] = []
    portal_emails: list[str] = []

    def add(op, obj):
        table = getattr(obj, "__tablename__", None)
        if not table:
            return
        if table == "audit_log":
            m = re.search(r"portal:(\S+)$", obj.actor or "") if op == "create" else None
            if m:
                portal_emails.append(m.group(1))
            if op == "create":
                detail = (obj.detail or "").strip()
                where = ""
                if obj.entity == "loan" and str(obj.entity_id).isdigit():
                    from ..models import Loan
                    num = session.connection().execute(
                        select(Loan.loan_number).where(Loan.id == int(obj.entity_id))).scalar()
                    where = f" on loan {num}" if num else ""
                    action_loans.append(int(obj.entity_id))
                actions.append(_humanize(obj.action) + where + (f": {detail[:300]}" if detail else ""))
            return
        if table in _SKIP_TABLES:
            return
        if actor.bulk:
            actor.counts[(table, op)] = actor.counts.get((table, op), 0) + 1
            return
        f = _fields(table, obj, op)
        if op == "update" and not f:
            return
        changes.append({"op": op, "entity": table, "entity_id": _pk(obj), "label": _label(table, obj)[:200],
                        "loan_id": _loan_of(table, obj), "fields": json.dumps(f, sort_keys=True, ensure_ascii=False,
                                                                                default=str)})

    for obj in list(session.new):
        add("create", obj)
    for obj in list(session.dirty):
        if session.is_modified(obj, include_collections=False):
            add("update", obj)
    for obj in list(session.deleted):
        add("delete", obj)
    if not changes and not actions:
        return
    if actor.kind == "visitor" and portal_emails:  # signing in: not signed in yet, but we know who's trying
        which = "investor" if "investor" in actor.name.lower() else "borrower"
        actor = replace(actor, name=f"{portal_emails[0]} ({which} portal)")
    write(session.connection(), actor, changes, actions, loan_id=action_loans[0] if action_loans else None)


def _summary(changes: list[dict], actions: list[str]) -> str:
    if actions:
        return "; ".join(actions)[:2000]
    verbs = {"create": "Created", "update": "Edited", "delete": "Deleted"}
    main = [c for c in changes if c["op"] != "bulk"]
    if not main:
        return "; ".join(c["label"] for c in changes)[:2000]
    # lead with what a person did, not the recalculations it caused
    first = main[0]
    text_ = f"{verbs[first['op']]} {first['label'][:1].lower() + first['label'][1:]}"
    if first["entity"] == "loans" or first["label"].startswith(("Loan ", "Setting ")):
        text_ = f"{verbs[first['op']]} {first['label']}"
    rest = len(main) - 1
    return text_ + (f", plus {rest} related change{'s' if rest != 1 else ''}" if rest else "")


def _digest(ev: dict, changes: list[dict]) -> str:
    payload = {k: ev[k] for k in ("at", "actor", "actor_kind", "actor_id", "ip", "device", "request",
                                  "request_id", "summary", "loan_id", "prev_hash")}
    payload["at"] = ev["at"].isoformat() if isinstance(ev["at"], datetime) else str(ev["at"])
    payload["changes"] = [[c["op"], c["entity"], c["entity_id"], c["label"], c["loan_id"], c["fields"]]
                          for c in changes]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def write(conn, actor: Actor, changes: list[dict], actions: list[str] | None = None, summary: str = "",
          loan_id: int | None = None):
    """Append one entry. Runs on the caller's connection, inside its transaction."""
    from ..models import ActivityChange, ActivityEvent, Borrower, Investor, now
    if conn.dialect.name == "postgresql":  # one writer at a time per company, so the chain can't fork
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(current_schema()))"))
    name = actor.name
    if not name and actor.kind in ("borrower", "investor") and actor.id.isdigit():
        model = Borrower if actor.kind == "borrower" else Investor
        found = conn.execute(select(model.name).where(model.id == int(actor.id))).scalar()
        name = f"{found or actor.kind.capitalize()} ({actor.kind} portal)"
    prev = conn.execute(select(ActivityEvent.hash).order_by(ActivityEvent.id.desc()).limit(1)).scalar() or GENESIS
    loan_id = loan_id or next((c["loan_id"] for c in changes if c.get("loan_id")), None)
    ev = {"at": now(), "actor": (name or "System")[:200], "actor_kind": actor.kind, "actor_id": actor.id[:40],
          "ip": actor.ip, "device": actor.device, "request": actor.request, "request_id": actor.request_id,
          "summary": summary or _summary(changes, actions or []), "loan_id": loan_id,
          "changes_count": len(changes), "prev_hash": prev}
    ev["hash"] = _digest(ev, changes)
    event_id = conn.execute(insert(ActivityEvent.__table__).values(**ev)).inserted_primary_key[0]
    if changes:
        conn.execute(insert(ActivityChange.__table__), [{**c, "event_id": event_id} for c in changes])
    return event_id


def finish_bulk(db, summary: str = "") -> None:
    """End of an import: one entry with how many records of each kind were created, edited or deleted."""
    actor = current()
    if not actor.bulk or not actor.counts:
        return
    changes = []
    for (table, op), n in sorted(actor.counts.items()):
        verb = {"create": "created", "update": "edited", "delete": "deleted"}[op]
        changes.append({"op": "bulk", "entity": table, "entity_id": "", "loan_id": None, "fields": "{}",
                        "label": f"{n:,} {entity_name(table).lower()} record{'s' if n != 1 else ''} {verb}"})
    total = sum(actor.counts.values())
    actor.counts = {}
    write(db.connection(), actor, changes, [], summary=summary or f"Bulk change: {total:,} records")


def record(db, summary: str, actor: Actor | None = None):
    """An entry with no data change of its own (e.g. a backup restored over this company)."""
    write(db.connection(), actor or current(), [], [], summary=summary)


# --- integrity ---

def verify(db, batch: int = 2000) -> dict:
    """Walk the whole chain. Reports the first entry that was altered, inserted out of place or removed."""
    from ..models import ActivityChange, ActivityEvent
    prev, count, last_id = GENESIS, 0, 0
    cols = [c.name for c in ActivityEvent.__table__.columns]
    while True:
        rows = db.execute(select(ActivityEvent.__table__).where(ActivityEvent.id > last_id)
                          .order_by(ActivityEvent.id).limit(batch)).mappings().all()
        if not rows:
            break
        ids = [r["id"] for r in rows]
        by_ev: dict[int, list[dict]] = {}
        for c in db.execute(select(ActivityChange.__table__).where(ActivityChange.event_id.in_(ids))
                            .order_by(ActivityChange.id)).mappings():
            by_ev.setdefault(c["event_id"], []).append(dict(c))
        for r in rows:
            ev = {k: r[k] for k in cols}
            if ev["prev_hash"] != prev:
                return {"ok": False, "count": count, "bad_id": ev["id"], "at": ev["at"],
                        "reason": "An entry before this one was removed or changed."}
            if _digest(ev, by_ev.get(ev["id"], [])) != ev["hash"]:
                return {"ok": False, "count": count, "bad_id": ev["id"], "at": ev["at"],
                        "reason": "This entry was changed after it was written."}
            prev, count, last_id = ev["hash"], count + 1, ev["id"]
    return {"ok": True, "count": count, "head": prev if count else "", "bad_id": None}
