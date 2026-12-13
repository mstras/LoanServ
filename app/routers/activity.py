"""Activity: the company's ledger of every change — who, what, when, from where — with an integrity check."""
import csv
import io
import json
import re
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select

from ..db import Base, Money, Rate, get_db
from ..deps import admin_only, redirect, render
from ..models import ActivityChange, ActivityEvent, Loan
from ..services import ledger, listing
from ..templating import local_zone, to_local
from .reports import _csv_cell

router = APIRouter(prefix="/activity")
KINDS = {"staff": "Staff", "borrower": "Borrower", "investor": "Investor", "visitor": "Visitor",
         "system": "System"}
OPS = {"create": "Created", "update": "Edited", "delete": "Deleted", "bulk": "Bulk"}


# --- showing values ---

def field_name(key: str) -> str:
    k = key.removesuffix("_id") if key.endswith("_id") and key != "id" else key
    t = k.replace("_", " ").strip()
    t = re.sub(r"\b(ach|adb|ein|tin|ssn|pdf|url|io|zip|nsf|hoa)\b", lambda m: m.group(1).upper(), t)
    return (t[:1].upper() + t[1:]) if t else key


def show(entity: str, key: str, v) -> str:
    if v is None or v == "":
        return "—"
    if v is True:
        return "Yes"
    if v is False:
        return "No"
    col = Base.metadata.tables.get(entity)
    col = col.columns.get(key) if col is not None else None
    if col is not None and isinstance(col.type, Money):
        try:
            return f"${float(v):,.2f}"
        except ValueError:
            return str(v)
    if col is not None and isinstance(col.type, Rate) and key.endswith("rate"):
        try:
            return f"{float(v) * 100:.4f}".rstrip("0").rstrip(".") + "%"
        except ValueError:
            return str(v)
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return f"{v[5:7]}/{v[8:10]}/{v[:4]}"
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?", v):
        return when(datetime.fromisoformat(v))
    return str(v)


def when(dt: datetime) -> str:
    loc = to_local(dt)
    tz = (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).astimezone(local_zone()).strftime("%Z")
    return loc.strftime("%m/%d/%Y %I:%M:%S %p").replace(" 0", " ") + f" {tz}"


def device(ua: str) -> str:
    if not ua:
        return ""
    browser = next((n for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                   ("CriOS", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari"))
                    if k in ua), "")
    os_ = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                               ("Windows", "Windows"), ("Mac OS X", "Mac"), ("Linux", "Linux")) if k in ua), "")
    return " on ".join(x for x in (browser, os_) if x) or ua[:60]


def change_rows(ch: ActivityChange) -> list[dict]:
    try:
        fields = json.loads(ch.fields or "{}")
    except ValueError:
        fields = {}
    rows = []
    for k, v in sorted(fields.items()):
        if ch.op in ("create", "delete"):
            val = v[1] if ch.op == "create" else v[0]
            # a new or deleted record: its id, timestamps and empty defaults say nothing
            if k in ("id", "created_at", "updated_at") or val in (0, "0", "0.00", "0.0000", False):
                continue
        rows.append({"field": field_name(k), "before": show(ch.entity, k, v[0]), "after": show(ch.entity, k, v[1])})
    return rows


# --- filtering ---

def _range(d: str, end=False):
    try:
        day = date.fromisoformat(d)
    except (TypeError, ValueError):
        return None
    loc = datetime.combine(day + timedelta(days=1) if end else day, time.min, tzinfo=local_zone())
    return loc.astimezone(timezone.utc).replace(tzinfo=None)


def _filtered(db, who="", kind="", what="", loan="", record="", start="", end="", q=""):
    """Events matching the filters (a SELECT of ActivityEvent ids), and the resolved loan."""
    sel = select(ActivityEvent.id)
    the_loan = None
    if who:
        sel = sel.where(ActivityEvent.actor == who)
    if kind in KINDS:
        sel = sel.where(ActivityEvent.actor_kind == kind)
    if loan:
        the_loan = db.get(Loan, int(loan)) if str(loan).isdigit() else None
        the_loan = the_loan or db.query(Loan).filter(func.lower(Loan.loan_number) == str(loan).lower()).first()
        lid = the_loan.id if the_loan else -1
        sel = sel.where(or_(ActivityEvent.loan_id == lid, ActivityEvent.id.in_(
            select(ActivityChange.event_id).where(ActivityChange.loan_id == lid))))
    if what:
        sel = sel.where(ActivityEvent.id.in_(select(ActivityChange.event_id).where(ActivityChange.entity == what)))
    if record and ":" in record:
        ent, rid = record.split(":", 1)
        sel = sel.where(ActivityEvent.id.in_(select(ActivityChange.event_id).where(
            ActivityChange.entity == ent, ActivityChange.entity_id == rid)))
    if (a := _range(start)) is not None:
        sel = sel.where(ActivityEvent.at >= a)
    if (b := _range(end, end=True)) is not None:
        sel = sel.where(ActivityEvent.at < b)
    if q.strip():
        like = f"%{q.strip()}%"
        sel = sel.where(or_(ActivityEvent.summary.ilike(like), ActivityEvent.actor.ilike(like),
                            ActivityEvent.ip.ilike(like), ActivityEvent.id.in_(
                                select(ActivityChange.event_id).where(ActivityChange.label.ilike(like)))))
    return sel, the_loan


def _groups(db, events: list[ActivityEvent]) -> list[dict]:
    """Entries saved in one request are shown together."""
    by_req: dict[str, list[ActivityEvent]] = {}
    for e in events:
        by_req.setdefault(e.request_id or f"e{e.id}", []).append(e)
    ids = [e.id for e in events]
    changes: dict[int, list[ActivityChange]] = {}
    for c in db.query(ActivityChange).filter(ActivityChange.event_id.in_(ids)).order_by(ActivityChange.id):
        changes.setdefault(c.event_id, []).append(c)
    out = []
    for req, evs in by_req.items():
        evs.sort(key=lambda e: e.id)
        first = evs[0]
        acts = [e for e in evs if e.changes_count == 0 or not e.summary.startswith(("Created", "Edited", "Deleted"))]
        chs = [c for e in evs for c in changes.get(e.id, [])]
        summary = "; ".join(dict.fromkeys(e.summary for e in acts)) if acts else first.summary
        if not acts and len(evs) > 1:
            n = len(chs) - 1
            summary = re_count(first.summary, n)
        out.append({"req": req, "first": first, "last": evs[-1], "events": evs, "changes": chs,
                    "summary": summary, "when": when(first.at), "kind": KINDS.get(first.actor_kind, ""),
                    "device": device(first.device), "loan_id": next((e.loan_id for e in evs if e.loan_id), None)})
    out.sort(key=lambda g: g["last"].id, reverse=True)
    return out


def re_count(summary: str, related: int) -> str:
    base = re.sub(r", plus \d+ related changes?$", "", summary)
    return base + (f", plus {related} related change{'s' if related != 1 else ''}" if related > 0 else "")


# --- pages ---

@router.get("")
def activity(request: Request, who: str = "", kind: str = "", what: str = "", loan: str = "", record: str = "",
             start: str = "", end: str = "", q: str = "", page: int = 1, per: int = 50,
             db=Depends(get_db), user=Depends(admin_only)):
    sel, the_loan = _filtered(db, who, kind, what, loan, record, start, end, q)
    sub = sel.subquery()
    groups_q = (select(ActivityEvent.request_id, func.max(ActivityEvent.id).label("last"))
                .where(ActivityEvent.id.in_(select(sub.c.id))).group_by(ActivityEvent.request_id))
    total = db.execute(select(func.count()).select_from(groups_q.subquery())).scalar() or 0
    per = per if per in listing.PER_PAGE else 50
    pages = max(1, -(-total // per))
    page = min(max(1, page), pages)
    reqs = [r.request_id for r in db.execute(groups_q.order_by(func.max(ActivityEvent.id).desc())
                                             .limit(per).offset((page - 1) * per))]
    events = (db.query(ActivityEvent).filter(ActivityEvent.request_id.in_(reqs), ActivityEvent.id.in_(select(sub.c.id)))
              .all()) if reqs else []
    groups = _groups(db, events)
    pg = {"rows": groups, "page": page, "pages": pages, "per": per, "total": total,
          "first": (page - 1) * per + 1 if total else 0, "last": min(page * per, total)}
    actors = [a for (a,) in db.query(ActivityEvent.actor).distinct().order_by(ActivityEvent.actor)]
    entities = sorted(((e, ledger.entity_name(e)) for (e,) in db.query(ActivityChange.entity).distinct()),
                      key=lambda x: x[1])
    stats = db.query(func.count(ActivityEvent.id), func.min(ActivityEvent.at)).one()
    head = db.query(ActivityEvent.hash).order_by(ActivityEvent.id.desc()).limit(1).scalar() or ""
    rec_label = ""
    if record and ":" in record:
        ent, rid = record.split(":", 1)
        c = db.query(ActivityChange).filter_by(entity=ent, entity_id=rid).order_by(ActivityChange.id.desc()).first()
        rec_label = c.label if c else f"{ledger.entity_name(ent)} #{rid}"
    filtered = any((who, kind, what, loan, record, start, end, q.strip()))
    return render(request, "activity/index.html", pg=pg, groups=groups, who=who, kind=kind, what=what,
                  loan=loan, the_loan=the_loan, record=record, rec_label=rec_label, start=start, end=end, q=q,
                  actors=actors, entities=entities, kinds=KINDS, ops=OPS, change_rows=change_rows,
                  entry_count=stats[0], since=stats[1], head=head, filtered=filtered,
                  verified=request.session.pop("ledger_verified", None))


@router.get("/entry/{req}")
def entry(request: Request, req: str, db=Depends(get_db), user=Depends(admin_only)):
    events = db.query(ActivityEvent).filter(ActivityEvent.request_id == req).order_by(ActivityEvent.id).all()
    if not events and req.startswith("e") and req[1:].isdigit():
        events = [e for e in [db.get(ActivityEvent, int(req[1:]))] if e]
    if not events:
        return redirect("/activity")
    g = _groups(db, events)[0]
    return render(request, "activity/entry.html", g=g, kinds=KINDS, ops=OPS, change_rows=change_rows,
                  when=when, device=device)


@router.post("/verify")
def verify(request: Request, db=Depends(get_db), user=Depends(admin_only)):
    res = ledger.verify(db)
    res["at"] = when(res["at"]) if res.get("at") else ""
    res["checked"] = when(datetime.now(timezone.utc))
    request.session["ledger_verified"] = res
    return redirect("/activity")


@router.get(".csv")
def export(request: Request, who: str = "", kind: str = "", what: str = "", loan: str = "", record: str = "",
           start: str = "", end: str = "", q: str = "", db=Depends(get_db), user=Depends(admin_only)):
    sel, _ = _filtered(db, who, kind, what, loan, record, start, end, q)
    ids = sel.order_by(ActivityEvent.id)

    def rows():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Entry", "Time (UTC)", f"Time ({local_zone().key})", "Who", "Type", "IP address", "Device",
                    "Request", "Summary", "Record", "Change", "Field", "Before", "After", "Entry hash"])
        last = 0
        while True:
            chunk = db.query(ActivityEvent).filter(ActivityEvent.id.in_(ids), ActivityEvent.id > last) \
                .order_by(ActivityEvent.id).limit(500).all()
            if not chunk:
                break
            chs: dict[int, list[ActivityChange]] = {}
            for c in db.query(ActivityChange).filter(ActivityChange.event_id.in_([e.id for e in chunk])) \
                    .order_by(ActivityChange.id):
                chs.setdefault(c.event_id, []).append(c)
            for e in chunk:
                base = [e.id, e.at.isoformat(), to_local(e.at).isoformat(sep=" "), e.actor,
                        KINDS.get(e.actor_kind, e.actor_kind), e.ip, e.device, e.request, e.summary]
                lines = [(c, r) for c in chs.get(e.id, []) for r in (change_rows(c) or [None])]
                for c, r in lines or [(None, None)]:
                    row = (base + ([c.label, OPS.get(c.op, c.op)] if c else ["", ""])
                           + ([r["field"], r["before"], r["after"]] if r else ["", "", ""]) + [e.hash])
                    w.writerow([_csv_cell(v) for v in row])
                buf.seek(0)
                yield buf.read()
                buf.seek(0)
                buf.truncate()
            last = chunk[-1].id

    name = f"activity-{date.today().isoformat()}.csv"
    return StreamingResponse(rows(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
