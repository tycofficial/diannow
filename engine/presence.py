"""Per-host presence for authorized viewers. Never expose pairing handles."""
from __future__ import annotations

import secrets
import time
import unicodedata

FORMS = frozenset(("iphone","ipad","android","tablet","win","mac","computer","phone"))


def label(value):
    if type(value) is not str:
        return ""
    text = "".join(c for c in value[:96] if unicodedata.category(c)[0]!="C")
    return " ".join(text.split())[:24].strip()


def identify(viewer, kind, name=None):
    if not viewer.current():
        return
    if type(kind) is str and kind in FORMS:
        viewer.form = kind
    if type(name) is str:
        viewer.display_name = label(name)
        for other in viewer.host.sessions.values():
            if other is not viewer and other.current() and other.device==viewer.device:
                other.display_name = viewer.display_name
    if viewer.slot:
        return
    existing = {s.device:s for s in viewer.host.sessions.values()
                if s is not viewer and s.current() and getattr(s,"slot",0)}
    other = existing.get(viewer.device)
    if other:
        viewer.slot,viewer.visit,viewer.since = other.slot,other.visit,other.since
        viewer.display_name = other.display_name
        viewer.form = viewer.form or other.form
    else:
        slots = {s.slot for s in existing.values()}
        viewer.slot = next(i for i in range(1,len(slots)+2) if i not in slots)
        viewer.visit = secrets.token_hex(6)
        viewer.since = time.monotonic()


def devices(viewer):
    if not viewer.current():
        return []
    now = time.monotonic()
    rows = {}
    for s in viewer.host.sessions.values():
        if not s.current() or not s.slot or s.joined is None:
            continue
        view = "ready"
        if now-s.activity>10:
            view = "waiting"
        elif s.hidden:
            view = "background"
        elif s.pending_park is None and not s.host.power.parked and s.host.guard.mode!="locked" and s.want_video:
            if s.target and s.target.mode in ("desktop","window","camera","isolated"):
                view = s.target.mode
        row = rows.get(s.device)
        weight = (view!="waiting",view not in ("background","ready"),not s.hidden,s.activity)
        if row is None:
            row = rows[s.device] = dict(number=s.slot,kind=s.form,name=s.display_name,mine=s.device==viewer.device,
                                         visit=s.visit,since=s.since,mode=view,weight=weight)
        if weight>=row["weight"]:
            row["mode"],row["weight"] = view,weight
        if s.form:
            row["kind"] = s.form
        if s.display_name:
            row["name"] = s.display_name
    for row in rows.values():
        row.pop("weight")
        row["seconds"] = max(0,int(now-row.pop("since")))
    return sorted(rows.values(),key=lambda r:(not r["mine"],r["number"]))
