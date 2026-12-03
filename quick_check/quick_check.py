#!/usr/bin/env python3
"""Quick check: a fast, separate run for the Meridian Lines x Solvo pilot.

It runs the gate, the treatment rules and the data checks of pilot_check.py on one weekly file,
in its own state folder, and writes four things into <state>/quick_out:

  slack_message.md      the headline figures and data alerts
  note_for_henrik.md    a short note for Henrik, with a preamble for Nadia ("To" left blank)
  chase_list.csv        what to chase, from the data only
  weekly_figures.csv    the figures table for the quick dashboard

No agents for the figures. One small agent step reads the meeting transcript for two things only: promises for
the chase list, and absences (leave, sickness, training) so those days are left out of the results, as in the
full run (--actions). It never writes to the full run's logs.

  quick_check.py --state DIR --file Pilot_Usage_Week_N.csv [--actions actions.json] [--evidence evidence.csv] [--as-week N]
  quick_check.py --state DIR --open-items OUT.csv      (lists open meeting promises, for the transcript step)

The state folder needs user_reference.csv, holiday_table.csv and stakeholders.csv.
--evidence is an optional read-only copy of the absence evidence the full run has gathered.
"""
import argparse
import csv
import json
import os
import shutil
import sys
from datetime import date, timedelta

import pilot_check as pc

QUICK_VERSION = "1.5"
LABEL = "Quick figures, not reviewed"
START = date(2026, 10, 5)


def rows(path):
    return list(csv.DictReader(open(path, encoding="utf-8"))) if os.path.exists(path) else []


def fig(figs, week, scope, basis, measure):
    for r in figs:
        if r["week"] == str(week) and r["scope"] == scope and r["basis"] == basis and r["measure"] == measure and r["user_id"] == "":
            return r
    return None


def n(x):
    f = float(x)
    return str(int(f)) if f == int(f) else f"{f:g}"


def pct(r):
    if not r or r["denominator"] in ("", "0"):
        return "n/a"
    v = float(r["numerator"]) / float(r["denominator"])
    return f"{pc.round_half_up(v * 100)}% ({n(r['numerator'])} of {n(r['denominator'])})"


def margin(r):
    if not r or r["denominator"] in ("", "0"):
        return "n/a"
    return f"{float(r['value']):.1f}% (on {n(r['denominator'])} accepted)"


def count(r):
    return n(r["numerator"]) if r else "n/a"


def adopting(r):
    return f"{n(r['numerator'])} of {n(r['denominator'])} pricers" if r else "n/a"


MEASURES = [("Margin on accepted recommendations (target: at least 3%)", "margin_on_accepted", margin),
            ("Accepted, with ignored in the base", "accepted_ignored_in_base", pct),
            ("Accepted, with ignored left out", "accepted_ignored_left_out", pct),
            ("Ignored (no action in the tool, outcome unknown)", "ignored", pct),
            ("Login rate", "login_rate", pct),
            ("Regular active use (no target set)", "pricers_adopting", adopting),
            ("Stale-data days", "stale_days", count)]
BASIS = "rule-adjusted"   # the quick check reports one set of figures only


def table(figs, week):
    out = [f"| Measure | Week {week} | Pilot to date |", "| --- | --- | --- |"]
    for label, key, f in MEASURES:
        out.append(f"| {label} | {f(fig(figs, week, 'week', BASIS, key))} | {f(fig(figs, week, 'pilot to date', BASIS, key))} |")
    return "\n".join(out)


def pl(k, word):
    k = int(k)
    return f"{k} {word}" if k == 1 else f"{k} {word}s"


def nice_date(d):
    try:
        y, m, dd = (int(x) for x in d.split("-"))
        return f"{dd} {date(y, m, dd).strftime('%B')}"
    except (ValueError, AttributeError):
        return d


def wk(r):
    return int(r.get("corrected_week") or r["pilot_week"])


def adjustments(wc, week, users):
    """What was left out to arrive at the figures, for the week and the pilot to date."""
    kinds = [("T04", "Pricers with no access to the tool", "They cannot use the tool, so their days say nothing about adoption"),
             ("T02", "People who view but do not price", "Their rows are not pricing activity"),
             ("T03", "Known absences (leave, sickness, training)", "Days a pricer was away are not days the tool went unused"),
             ("T05", "Days when the booking data was late", "Recommendations made on stale data do not show what the tool can do"),
             ("T07", "Duplicate rows", "Counted once"),
             ("T06", "Rows with a date that could not be read", "Left out until the date is confirmed")]
    out = []
    for rule, label, why in kinds:
        w_rows = [r for r in wc if r["rule"] == rule and wk(r) == week]
        p_rows = [r for r in wc if r["rule"] == rule and wk(r) <= week]
        if not p_rows:
            continue
        names = sorted({users[r["user_id"]]["name"] for r in (w_rows or p_rows) if r["user_id"] in users})
        dates = sorted({r["clean_date"] or r["date"] for r in w_rows}) if rule == "T05" else []
        detail = ", ".join(dates) if dates else (", ".join(names) if rule != "T05" else "")
        out.append({"week": week, "adjustment": label, "rows_this_week": len(w_rows), "rows_pilot_to_date": len(p_rows), "who_or_when": detail, "why": why})
    tot_w, tot_p = sum(1 for r in wc if wk(r) == week), sum(1 for r in wc if wk(r) <= week)
    kept_w = sum(1 for r in wc if wk(r) == week and not r["rule"])
    kept_p = sum(1 for r in wc if wk(r) <= week and not r["rule"])
    out.append({"week": week, "adjustment": "Rows kept for the figures", "rows_this_week": kept_w, "rows_pilot_to_date": kept_p,
                "who_or_when": f"of {tot_w} rows in the week's file and {tot_p} in the pilot to date", "why": "Pricers with access, on working days with fresh data"})
    return out


def health(figs, week, users, wk_find, overdue, adj):
    """Red, amber or green for each area, with the reason. The thresholds are proposed and easy to change."""
    def num(scope, m, part="value"):
        r = fig(figs, week, scope, BASIS, m)
        try:
            return float(r[part]) if r and r[part] != "" else None
        except ValueError:
            return None
    H = [("File check", "Green", "The weekly file passed every check at the gate")]
    mw, mp = num("week", "margin_on_accepted"), num("pilot to date", "margin_on_accepted")
    below = [x for x in (mw, mp) if x is not None and x < 3]
    H.append(("Margin against the 3% target", ["Green", "Amber", "Red"][len(below)],
              f"Week {mw:.1f}%, pilot to date {mp:.1f}%" if mw is not None and mp is not None else "No accepted recommendations to measure"))
    stale = int(num("week", "stale_days", "numerator") or 0)
    H.append(("Data feed", "Green" if stale == 0 else "Amber" if stale == 1 else "Red", f"{pl(stale, 'day')} of late booking data this week"))
    pricers = [u for u in users.values() if u["type"].strip().lower() == "pricer"]
    noacc = [u["name"] for u in pricers if not u["access_start_date"].strip()]
    H.append(("Access to the tool", "Green" if not noacc else "Red" if len(noacc) * 2 > len(pricers) else "Amber",
              f"{len(noacc)} of {len(pricers)} pricers have no access" + (f" ({', '.join(noacc)})" if noacc else "")))
    a, d = num("pilot to date", "pricers_adopting", "numerator"), num("pilot to date", "pricers_adopting", "denominator")
    if d:
        share = a / d  # 0 to 50% red, above 50 to 75% amber, above 75% green
        H.append(("Regular active use", "Green" if share > 0.75 else "Amber" if share > 0.5 else "Red",
                  f"{int(a)} of {int(d)} pricers with access ({pc.round_half_up(share * 100)}%), pilot to date. No target has been set, so this is rated on the share of pricers with access"))
    H.append(("Promises from meetings", "Green" if overdue == 0 else "Amber" if overdue <= 2 else "Red", (f"{overdue} promises past their date and not reported done" if overdue != 1 else "1 promise past its date and not reported done")))
    reds, ambers = [h for h in H if h[1] == "Red"], [h for h in H if h[1] == "Amber"]
    margin_red = any(h[0].startswith("Margin") and h[1] == "Red" for h in H)
    overall = "Red" if margin_red or len(reds) >= 2 else "Amber" if reds or ambers else "Green"
    why = "; ".join(h[0] for h in reds + ambers) or "Every area is green"
    return [("Overall", overall, ("Needs attention: " + why) if overall != "Green" else why)] + H


def pricer_status(figs, week, users):
    out = []
    for uid, u in users.items():
        if u["type"].strip().lower() != "pricer":
            continue
        r = next((x for x in figs if x["week"] == str(week) and x["scope"] == "pilot to date" and x["basis"] == BASIS
                  and x["measure"] == "active_days" and x["user_id"] == uid), None)
        if not u["access_start_date"].strip():
            st = "No access"
        elif not r:
            st = "Away or no working days"
        else:
            st = "In regular active use" if r["value"] == "adopting" else "Not yet in regular active use"
        out.append({"week": week, "user_id": uid, "pricer": u["name"], "status_pilot_to_date": st,
                    "active_days": n(r["numerator"]) if r else "", "working_days": n(r["denominator"]) if r else ""})
    return out


def keep_weeks(path, fields, new, week):
    """One block of rows per week: this week's rows replace any earlier ones for the same week."""
    old = [r for r in rows(path) if r["week"] != str(week)]
    allr = sorted(old + [{k: str(v) for k, v in r.items()} for r in new], key=lambda r: int(r["week"]))
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(allr)


def save_wins(qo, actions, week):
    w = []
    for x in (actions or {}).get("wins", []):
        w.append({"week": week, "who": x.get("who", ""), "win": x.get("win", ""), "quote": x.get("quote", ""),
                  "timestamp": x.get("timestamp", ""), "meeting_date": (actions or {}).get("meeting_date", "")})
    if actions is not None:
        keep_weeks(f"{qo}/wins.csv", ["week", "who", "win", "quote", "timestamp", "meeting_date"], w, week)
    return rows(f"{qo}/wins.csv")


TEAL, GREY, RAG = "#0F4C5C", "#6B7280", {"Green": "#5FB36A", "Amber": "#F5B83D", "Red": "#E05C54"}


def steerco(figs, week, span_end, users, hl, adj, chase, wins):
    """The weekly steering pack, slide by slide, as a build spec for Google Slides and as readable text.
    Every line comes from the figures, the health ratings, the chase list and the wins. Nothing is judged here."""
    g = lambda s_, m, w_=week: fig(figs, w_, s_, BASIS, m)
    P = f"w{week}"
    slides, md = [], [f"# Steering pack, pilot week {week}", "", f"{LABEL}. Definitions are proposed, to be agreed with Halden.", ""]

    def title(sid, text, y=0.35, size=24):
        return {"id": f"{sid}_title", "type": "text", "x": 0.5, "y": y, "w": 9, "h": 0.95, "text": text, "size": size, "bold": True, "color": TEAL}

    def foot(sid, text):
        return {"id": f"{sid}_foot", "type": "text", "x": 0.5, "y": 5.2, "w": 9, "h": 0.35, "text": text, "size": 10, "color": GREY}

    def add(n, ttl, elements, lines):
        sid = f"{P}_s{n}"
        slides.append({"id": sid, "layout": "BLANK", "elements": [title(sid, ttl)] + elements + [foot(sid, f"Pilot week {week} of 12. {LABEL}.")]})
        md.extend([f"## Slide {n}: {ttl}", ""] + lines + [""])

    # 1 title
    sid = f"{P}_s1"
    overall = hl[0][1]
    slides.append({"id": sid, "layout": "BLANK", "elements": [
        {"id": f"{sid}_title", "type": "text", "x": 0.5, "y": 1.0, "w": 9, "h": 1.3, "text": "Meridian Lines x Solvo pricing pilot", "size": 32, "bold": True, "color": TEAL},
        {"id": f"{sid}_sub", "type": "text", "x": 0.5, "y": 2.4, "w": 9, "h": 0.5, "text": f"Steering update, pilot week {week} of 12. Data to {span_end}.", "size": 18},
        {"id": f"{sid}_rag", "type": "round_rect", "x": 0.5, "y": 3.3, "w": 3.2, "h": 0.6, "fill": RAG[overall], "text": f"Overall health: {overall.upper()}", "size": 18, "bold": True, "align": "CENTER"},
        {"id": f"{sid}_why", "type": "text", "x": 3.9, "y": 3.25, "w": 5.6, "h": 0.9, "text": hl[0][2], "size": 14},
        foot(sid, f"{LABEL}. Adjusted figures. Definitions are proposed, to be agreed with Halden.")]})
    md += ["## Slide 1: Title", "", "Meridian Lines x Solvo pricing pilot", f"Steering update, pilot week {week} of 12. Data to {span_end}.", f"Overall health: {overall.upper()}. {hl[0][2]}", ""]

    # 2 asks
    pricers = [u for u in users.values() if u["type"].strip().lower() == "pricer"]
    noacc = [u for u in pricers if not u["access_start_date"].strip()]
    a_, d_ = g("pilot to date", "pricers_adopting"), None
    asks = []
    if noacc:
        owners = sorted({u.get("relationship_owner") or "To confirm" for u in noacc})
        asks.append((f"Set up tool access for {' and '.join(u['name'] for u in noacc)}", f"{len(noacc)} of {len(pricers)} pricers cannot use the tool, so the results rest on the others", ", ".join(owners)))
    stale_w, stale_p = count(g("week", "stale_days")), count(g("pilot to date", "stale_days"))
    if stale_w not in ("0", "n/a"):
        asks.append(("Confirm the late-data alert is live and who receives it", f"{pl(stale_w, 'day')} of late booking data this week, {stale_p} in the pilot to date", "Owner of the data feed"))
    over = [c for c in chase if c["source"] == "Meeting" and c["status"] == "To chase" and c["item"].startswith("OVERDUE")]
    target = ("Agree a target for regular active use", f"Without a target this test cannot be passed or failed. Now {adopting(a_)}", "Steering group")
    for c in over[: max(0, 3 - len(asks))]:
        owner, _, task = c["item"].replace("OVERDUE. ", "").partition(": ")
        asks.append((task[:1].upper() + task[1:], f"Promised for {nice_date(c['due'])} and not reported done", owner))
    asks.append(target)
    add(2, f"We need {len(asks)} decisions or actions from this group",
        [{"id": f"{P}_s2_table", "type": "table", "x": 0.5, "y": 1.3, "w": 9, "rows": [["What we need", "Why it matters", "Who"]] + [list(x) for x in asks],
          "header": True, "size": 14, "col_widths": [3.9, 3.5, 1.6], "header_fill": TEAL, "header_color": "#FFFFFF", "row_h": 0.7}],
        ["| What we need | Why it matters | Who |", "| --- | --- | --- |"] + [f"| {x[0]} | {x[1]} | {x[2]} |" for x in asks])

    # 3 success tests
    mp = g("pilot to date", "margin_on_accepted")
    mval = float(mp["value"]) if mp and mp["denominator"] not in ("", "0") else None
    proven = mval is not None and mval >= 3
    tests = [("Margin on accepted, at least 3%", "Proven so far" if proven else "Not yet proven", f"{margin(mp)}, pilot to date", "Hold above 3% as more pricers get access" if proven else "Margin on accepted back to 3% or more"),
             ("Adoption", "No target agreed", f"{adopting(a_)} in regular active use", "A target agreed by this group"),
             ("Volume held on key accounts", "Cannot be measured", "The weekly file has no key-account marker", "The list of key accounts"),
             ("The desk wants it", "Not assessed here", "Needs the desk head's view from a meeting", "Julia to assess from the meetings")]
    add(3, ("Margin is above the 3% target; the other tests cannot be judged yet" if proven else "Margin is below the 3% target; the other tests cannot be judged yet"),
        [{"id": f"{P}_s3_table", "type": "table", "x": 0.5, "y": 1.3, "w": 9, "rows": [["Success test", "Verdict", "Evidence", "What closes the gap"]] + [list(t) for t in tests],
          "header": True, "size": 14, "col_widths": [2.3, 1.7, 2.6, 2.4], "header_fill": TEAL, "header_color": "#FFFFFF", "row_h": 0.7}],
        ["| Success test | Verdict | Evidence | What closes the gap |", "| --- | --- | --- | --- |"] + [f"| {' | '.join(t)} |" for t in tests])

    # 4 headline figures
    mw, acc = g("week", "margin_on_accepted"), g("week", "accepted_ignored_in_base")
    t4 = (f"Week {week}: margin {float(mw['value']):.1f}% on accepted, and {pc.round_half_up(float(acc['numerator']) / float(acc['denominator']) * 100)}% of recommendations accepted"
          if mw and acc and mw["denominator"] not in ("", "0") and acc["denominator"] not in ("", "0") else f"Week {week}: headline figures")
    short = ["Margin on accepted (target 3%)", "Accepted, ignored in the base", "Accepted, ignored left out", "Ignored (outcome unknown)",
             "Login rate", "Regular active use (no target)", "Stale-data days"]
    frows = [[short[i], f(g("week", key)), f(g("pilot to date", key))] for i, (label, key, f) in enumerate(MEASURES)]
    add(4, t4, [{"id": f"{P}_s4_table", "type": "table", "x": 0.5, "y": 1.3, "w": 9, "rows": [["Measure (adjusted)", f"Week {week}", "Pilot to date"]] + frows,
                 "header": True, "size": 14, "col_widths": [3.8, 2.6, 2.6], "col_align": ["START", "END", "END"], "header_fill": TEAL, "header_color": "#FFFFFF", "row_h": 0.42}],
        ["| Measure (adjusted) | Week | Pilot to date |", "| --- | --- | --- |"] + [f"| {' | '.join(r)} |" for r in frows])

    # 5 adjustments
    kept = adj[-1]
    arows = [[x["adjustment"], str(x["rows_this_week"]), str(x["rows_pilot_to_date"]), x["why"]] for x in adj[:-1]]
    tot = kept["who_or_when"].split(" and ")[-1].split(" ")[0]
    add(5, f"{kept['rows_pilot_to_date']} of {tot} rows are kept for the figures",
        [{"id": f"{P}_s5_table", "type": "table", "x": 0.5, "y": 1.3, "w": 9, "rows": [["Left out", "Week", "To date", "Why"]] + arows,
          "header": True, "size": 14, "col_widths": [3.1, 0.9, 1.0, 4.0], "col_align": ["START", "END", "END", "START"], "header_fill": TEAL, "header_color": "#FFFFFF", "row_h": 0.66},
         ], [f"Kept: {kept['rows_this_week']} rows this week and {kept['rows_pilot_to_date']} in the pilot to date ({kept['who_or_when']}).", "",
             "| Left out | Rows this week | Rows to date | Why |", "| --- | --- | --- | --- |"] + [f"| {' | '.join(r)} |" for r in arows])
    slides[-1]["elements"][-1]["text"] = f"Kept: {kept['rows_this_week']} rows this week, {kept['rows_pilot_to_date']} in the pilot to date. {LABEL}."

    # 6 trend
    weeks = sorted({int(f["week"]) for f in figs if int(f["week"]) <= week})[-6:]
    low = [w_ for w_ in weeks if (lambda r: r and r["denominator"] not in ("", "0") and float(r["value"]) < 3)(g("week", "margin_on_accepted", w_))]
    trows = [[str(w_), margin(g("week", "margin_on_accepted", w_)), pct(g("week", "accepted_ignored_in_base", w_)), pct(g("week", "login_rate", w_)),
              adopting(g("week", "pricers_adopting", w_)), count(g("week", "stale_days", w_))] for w_ in weeks]
    add(6, ("Margin on accepted has stayed above 3% in every week so far" if not low else f"Margin on accepted fell below 3% in week {', '.join(map(str, low))}"),
        [{"id": f"{P}_s6_table", "type": "table", "x": 0.5, "y": 1.3, "w": 9, "rows": [["Week", "Margin on accepted", "Accepted", "Login rate", "Active use", "Stale days"]] + trows,
          "header": True, "size": 14, "col_widths": [0.9, 2.3, 1.9, 1.6, 1.4, 0.9], "header_fill": TEAL, "header_color": "#FFFFFF", "row_h": 0.45}],
        ["| Week | Margin on accepted | Accepted, ignored in the base | Login rate | Regular active use | Stale days |", "| --- | --- | --- | --- | --- | --- |"] + [f"| {' | '.join(r)} |" for r in trows])

    # 7 issues and risks
    bad = [h for h in hl[1:] if h[1] in ("Red", "Amber")]
    issues = [f"{h[1]}: {h[0]}. {h[2].split('. No target')[0]}" for h in sorted(bad, key=lambda h: h[1] != "Red")]
    issues.append("The measures in this pack are still proposed, to be agreed with Halden")
    add(7, (f"{len(bad)} areas need attention" if len(bad) != 1 else "1 area needs attention") if bad else "No area is rated amber or red this week",
        [{"id": f"{P}_s7_body", "type": "text", "x": 0.5, "y": 1.4, "w": 9, "h": 3.5, "text": "\n".join(issues), "size": 16, "bullets": True, "space_below": 8}],
        ["- " + i for i in issues])

    # 8 wins
    recent = [w_ for w_ in wins if int(w_["week"]) in (week, week - 1)]
    recent = sorted(recent, key=lambda w_: -int(w_["week"]))[:3]
    wl = [f"“{w_['quote']}” {w_['who']}, week {w_['week']} meeting, {w_['timestamp']}" for w_ in recent] or ["No wins were recorded in the meetings of the last two weeks"]
    add(8, "Wins reported by the desk and the sponsor" if recent else "No wins recorded in the last two weeks",
        [{"id": f"{P}_s8_body", "type": "text", "x": 0.5, "y": 1.4, "w": 9, "h": 3.6, "text": "\n".join(wl), "size": 16, "bullets": True, "space_below": 10}],
        ["- " + x for x in wl] + ["", "As reported in the meetings. The quick check does not test these against the data."])
    slides[-1]["elements"][-1]["text"] = f"As reported in the meetings, not tested against the data. Pilot week {week} of 12. {LABEL}."
    return {"slides": slides}, "\n".join(md) + "\n"




def chase_list(state, week, users, evidence_given):
    out_dir = os.path.join(state, "out")
    wc, findings, awaiting = rows(f"{out_dir}/working_copy.csv"), rows(f"{out_dir}/findings_log.csv"), rows(f"{out_dir}/awaiting_decision.csv")
    items = []

    def add(key, item, who, why, first):
        items.append({"key": key, "source": "Weekly file", "item": item, "who_to_chase": who, "due": "", "why": why,
                      "week_first_seen": first, "week_last_seen": week, "status": "To chase"})

    # pricers with no access
    for uid, u in users.items():
        if u["type"].strip().lower() == "pricer" and not u["access_start_date"].strip():
            add(f"access-{uid}", f"Access to the tool for {u['name']} ({uid})", u.get("relationship_owner") or "To confirm",
                "No access date on record, so every day is left out of the results", 1)
    # stale-data days
    for f in findings:
        if f["check_id"] == "T05":
            add(f"stale-{f['value'][:10]}", f"Late booking data on {f['value'][:10]}", "Owner of the data feed (to confirm)",
                f"{f['value']}. {f['description']}", f["week"])
    # possible absences on public holidays
    for a in awaiting:
        add("absence-" + a["detail"][:40], "Confirm: " + a["detail"], "Meridian desk, through Halden",
            "Counts as a working day until confirmed", a["week"])
    # pricers with access and no login all week, with no absence on record
    for uid, u in users.items():
        mine = [r for r in wc if r.get("user_id") == uid and r.get("pilot_week") == str(week) and r.get("day_status") == "0"]
        if u["type"].strip().lower() == "pricer" and u["access_start_date"].strip() and len(mine) >= 3:
            add(f"nologin-{uid}", f"{u['name']} ({uid}) did not log in on {len(mine)} working days in week {week}",
                u.get("relationship_owner") or "To confirm", "No absence on record" + ("" if evidence_given else " (no transcript read so far)"), week)
    # problems in the file that only the sender can fix
    labels = {"D01": "duplicate row", "D02": "a name spelled two ways", "D03": "blank minutes on a login day", "D04": "mixed date formats",
              "D21": "counts that do not add up", "D22": "dates outside the pilot calendar", "D23": "blank or zero in the wrong place", "D24": "leftovers from hand editing"}
    for f in findings:
        if f["check_id"] in labels and f["week"] == str(week):
            where = f"{f['source_file']} line {f['source_line']}" if f["source_line"] else f["value"][:80]
            add(f"file-{f['check_id']}", f"Fix in the weekly file: {labels[f['check_id']]} (latest: {where})",
                "Whoever sends the weekly file (to confirm)", f["description"], week)
    return items


FIELDS = ["key", "source", "item", "who_to_chase", "due", "why", "week_first_seen", "week_last_seen", "status"]


def meeting_items(old, actions, week, run_date):
    """Promises from the meeting transcript. New ones are added; ones already listed are updated, never duplicated."""
    n_old = sum(1 for k in old if k.startswith("meet-"))
    for i, a in enumerate(actions.get("new_items", []), 1):
        key = f"meet-{n_old + i:03d}"
        old[key] = {"key": key, "source": "Meeting", "item": f"{a.get('owner', '')}: {a.get('task', '')}", "who_to_chase": a.get("owner", ""),
                    "due": a.get("due_date") or a.get("due_words", ""), "why": f"Promised in the week {week} meeting at {a.get('timestamp', '')}: \"{a.get('quote', '')}\"",
                    "week_first_seen": week, "week_last_seen": week, "status": "To chase"}
    for u in actions.get("updates", []):
        r = old.get(u.get("key"))
        if not r or r["source"] != "Meeting" or u.get("said") in (None, "", "not mentioned"):
            continue
        r["week_last_seen"] = week
        note = f" Week {week} meeting at {u.get('timestamp', '')}: \"{u.get('quote', '')}\""
        locked = r["status"] in ("Chased, waiting", "Resolved")  # a status Julia set is kept
        if u["said"] == "done":
            r["why"] += note
            if not locked:
                r["status"] = "Reported done, to confirm"
        elif u["said"] == "new date":
            r["why"] += f" Moved from {r['due'] or 'no date'}." + note
            r["due"] = u.get("due_date") or u.get("due_words", r["due"])
        else:
            r["why"] += note
    for r in old.values():
        if r["source"] == "Meeting" and r["status"] == "To chase" and len(r["due"]) == 10 and r["due"][4] == "-" and r["due"] < run_date \
                and "OVERDUE" not in r["item"]:
            r["item"] = "OVERDUE. " + r["item"]


def merge_chase(state, new, week, actions=None, run_date=""):
    """Keep one line per item across weeks. An item not seen again is marked 'Not seen this week', never deleted."""
    path = os.path.join(state, "quick_out", "chase_list.csv")
    old = {r["key"]: r for r in rows(path)}
    if actions:
        meeting_items(old, actions, week, run_date)
    seen = set()
    for it in new:
        seen.add(it["key"])
        if it["key"] in old:
            it["week_first_seen"] = old[it["key"]]["week_first_seen"]
            if old[it["key"]]["status"] not in ("To chase", "Not seen this week"):
                it["status"] = old[it["key"]]["status"]  # keep a status Julia set
        old[it["key"]] = it
    for k, r in old.items():
        if k not in seen and r["status"] == "To chase" and r["source"] == "Weekly file" and not k.startswith("stale-"):
            r["status"] = "Not seen this week"
    out = sorted(old.values(), key=lambda r: (r["source"], str(r["week_first_seen"]), r["key"]))
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--file")
    ap.add_argument("--actions")
    ap.add_argument("--open-items")
    ap.add_argument("--evidence")
    ap.add_argument("--confirmed-absences")
    ap.add_argument("--as-week", type=int)
    a = ap.parse_args()
    qo = os.path.join(a.state, "quick_out")
    os.makedirs(qo, exist_ok=True)
    if a.open_items:
        opn = [r for r in rows(f"{qo}/chase_list.csv") if r["source"] == "Meeting" and r["status"] != "Resolved"]
        with open(a.open_items, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["key", "item", "due", "status"], extrasaction="ignore")
            w.writeheader()
            w.writerows(opn)
        print(json.dumps({"open_meeting_items": len(opn)}))
        return
    ev = os.path.join(a.state, "evidence.csv")
    if a.evidence and os.path.exists(a.evidence):
        shutil.copyfile(a.evidence, ev)
    elif not os.path.exists(ev):
        open(ev, "w").write("user_id,start_date,end_date,kind,source\n")
    # absences from this week's transcript are added to the ones already known; undated ones go on the chase list instead
    actions = json.load(open(a.actions, encoding="utf-8")) if a.actions and os.path.exists(a.actions) else None
    undated = []
    if actions:
        known = rows(ev)
        have = {(r["user_id"], r["start_date"], r["end_date"], r["kind"]) for r in known}
        for x in actions.get("absences", []):
            if x.get("kind") not in ("leave", "sickness", "training"):
                continue
            if x.get("user_id") and x.get("start_date"):
                row = {"user_id": x["user_id"], "start_date": x["start_date"], "end_date": x.get("end_date") or x["start_date"], "kind": x["kind"],
                       "source": f"Meeting on {actions.get('meeting_date', '')} at {x.get('timestamp', '')}"}
                if (row["user_id"], row["start_date"], row["end_date"], row["kind"]) not in have:
                    known.append(row)
                    have.add((row["user_id"], row["start_date"], row["end_date"], row["kind"]))
            else:
                undated.append(x)
        with open(ev, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["user_id", "start_date", "end_date", "kind", "source"])
            w.writeheader()
            w.writerows(known)
    # absences Julia has confirmed by hand (the absences_confirmed tab) are added in the same way
    confirmed_names = set()
    if a.confirmed_absences and os.path.exists(a.confirmed_absences):
        known = rows(ev)
        have = {(r["user_id"], r["start_date"], r["end_date"], r["kind"]) for r in known}
        for x in rows(a.confirmed_absences):
            kind = (x.get("kind") or "").strip().lower()
            if not x.get("user_id") or not x.get("start_date") or kind not in ("leave", "sickness", "training"):
                continue
            row = {"user_id": x["user_id"].strip(), "start_date": x["start_date"].strip(), "end_date": (x.get("end_date") or x["start_date"]).strip(),
                   "kind": kind, "source": "Confirmed by Julia" + (f": {x['note']}" if x.get("note") else "")}
            if (row["user_id"], row["start_date"], row["end_date"], row["kind"]) not in have:
                known.append(row)
                have.add((row["user_id"], row["start_date"], row["end_date"], row["kind"]))
        with open(ev, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["user_id", "start_date", "end_date", "kind", "source"])
            w.writeheader()
            w.writerows(known)
    evidence_given = len(rows(ev)) > 0

    res = pc.run(a.state, a.file, a.as_week)
    if res["status"] != "done":
        msg = (f"*Meridian pilot, quick check: file NOT safe to run*\n{os.path.basename(a.file)} stopped at the file check.\n"
               f"Reason: {res['reason']}\nDetail: {json.dumps(res.get('detail'), default=str)[:600]}\nNothing was calculated and nothing was changed.")
        open(f"{qo}/slack_message.md", "w", encoding="utf-8").write(msg + "\n")
        print(json.dumps({"status": "stopped at the file check", "reason": res["reason"]}, indent=1))
        sys.exit(2)

    week = res["week"]
    users = {r["user_id"]: r for r in rows(os.path.join(a.state, "user_reference.csv"))}
    figs = rows(os.path.join(a.state, "out", "weekly_figures.csv"))
    findings = rows(os.path.join(a.state, "out", "findings_log.csv"))
    shutil.copyfile(os.path.join(a.state, "out", "weekly_figures.csv"), f"{qo}/weekly_figures.csv")
    mon = START + timedelta(days=7 * (week - 1))
    span = f"{mon.day} to {(mon + timedelta(days=4)).day} {(mon + timedelta(days=4)).strftime('%B %Y')}" if mon.month == (mon + timedelta(days=4)).month \
        else f"{mon.day} {mon.strftime('%B')} to {(mon + timedelta(days=4)).day} {(mon + timedelta(days=4)).strftime('%B %Y')}"
    wk_find = [f for f in findings if f["week"] == str(week)]
    new_items = chase_list(a.state, week, users, evidence_given)
    for x in undated:
        new_items.append({"key": f"absence-undated-{x.get('who', '')}-{x.get('timestamp', '')}", "source": "Meeting",
                          "item": f"Confirm the dates: {x.get('who', '')}, {x.get('kind', '')} ({x.get('days_in_words', '')})", "who_to_chase": "Meridian desk, through Halden",
                          "due": "", "why": f"Mentioned in the week {week} meeting at {x.get('timestamp', '')} without dates, so the days still count: \"{x.get('quote', '')}\"",
                          "week_first_seen": week, "week_last_seen": week, "status": "To chase"})
    chase = merge_chase(a.state, new_items, week, actions, res["simulated_run_date"])
    # an absence waiting for its dates is closed once dates for that person are on record, from a later meeting or from Julia
    dated = {users[r["user_id"]]["name"] for r in rows(ev) if r["user_id"] in users and r["kind"] in ("leave", "sickness")}
    changed = False
    for c in chase:
        if c["key"].startswith("absence-undated-") and c["status"] == "To chase" and any(c["key"].startswith(f"absence-undated-{nm}-") for nm in dated):
            c["status"], changed = "Resolved", True
            c["why"] += " Dates now on record."
    if changed:
        with open(f"{qo}/chase_list.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(chase)
    open_chase = [c for c in chase if c["status"] == "To chase"]
    from_meet = sum(1 for c in open_chase if c["source"] == "Meeting")
    overdue = sum(1 for c in open_chase if c["item"].startswith("OVERDUE"))
    n_abs = len(rows(ev))
    basis_note = (f"Absences mentioned in meetings so far are taken out of the rule-adjusted figures ({n_abs} on record)." if actions or evidence_given else
                  "No transcript was read, so absences mentioned in meetings are not taken out. The full weekly run may show slightly different rule-adjusted figures.")

    wc = rows(os.path.join(a.state, "out", "working_copy.csv"))
    adj = adjustments(wc, week, users)
    hl = health(figs, week, users, wk_find, overdue, adj)
    keep_weeks(f"{qo}/adjustments.csv", ["week", "adjustment", "rows_this_week", "rows_pilot_to_date", "who_or_when", "why"], adj, week)
    keep_weeks(f"{qo}/health.csv", ["week", "area", "status", "reason"], [{"week": week, "area": h[0], "status": h[1], "reason": h[2]} for h in hl], week)
    ps = [p for w_ in sorted({int(f["week"]) for f in figs}) for p in pricer_status(figs, w_, users)]
    with open(f"{qo}/pricers.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["week", "user_id", "pricer", "status_pilot_to_date", "active_days", "working_days"])
        w.writeheader()
        w.writerows(ps)
    wins = save_wins(qo, actions, week)
    wk_wins = [w_ for w_ in wins if w_["week"] == str(week)]
    span_end = f"Friday {(mon + timedelta(days=4)).day} {(mon + timedelta(days=4)).strftime('%B %Y')}"
    spec, deck_md = steerco(figs, week, span_end, users, hl, adj, chase, wins)
    json.dump(spec, open(f"{qo}/steerco_deck_spec.json", "w", encoding="utf-8"), ensure_ascii=False)
    open(f"{qo}/steerco_deck.md", "w", encoding="utf-8").write(deck_md)
    adj_lines = [f"- {x['adjustment']}: {pl(x['rows_this_week'], 'row')} this week, {x['rows_pilot_to_date']} pilot to date"
                 + (f" ({x['who_or_when']})" if x["who_or_when"] else "") + f". {x['why']}." for x in adj]

    # ---- Slack message (one set of figures: adjusted)
    g = lambda s_, m: fig(figs, week, s_, BASIS, m)
    L = [f"*Meridian pilot, quick check: week {week} ({span})*", f"_{LABEL}. Separate from the full weekly run._", "",
         f"*Overall health: {hl[0][1].upper()}.* {hl[0][2]}"]
    L += [f"- {h[1]}: {h[0]}. {h[2]}" for h in hl[1:]]
    L += ["", "*File check:* safe to run.", "", "*Figures (adjusted)*"]
    L += [f"- {label}: week {f(g('week', key))}; pilot to date {f(g('pilot to date', key))}" for label, key, f in MEASURES]
    L += ["", "*Adjustments made to arrive at these figures*"] + adj_lines
    L += ["", f"*Wins from this week's meeting ({len(wk_wins)})*"]
    L += [f"- {w_['win']} ({w_['who']}, {w_['timestamp']}): \"{w_['quote']}\"" for w_ in wk_wins] or ["- None recorded" if actions else "- No transcript was read"]
    L += ["", f"*Data alerts this week ({len(wk_find)}):*"]
    L += [f"- {f['check_id']}: {f['description']}" + (f" ({f['source_file']} line {f['source_line']})" if f["source_line"] else "") for f in wk_find] or ["- None"]
    L += ["", f"*Chase List:* {len(open_chase)} open item(s): {from_meet} from meetings ({overdue} overdue), {len(open_chase) - from_meet} from the weekly file."
          + ("" if actions else " No transcript was read this week.") + " *Draft note for Henrik:* saved in Gmail drafts, \"To\" blank. *Steering pack:* new deck for this week.",
          basis_note, f"Script {res['script_version']}, rulebook {res['rulebook_version']}, quick check {QUICK_VERSION}."]
    open(f"{qo}/slack_message.md", "w", encoding="utf-8").write("\n".join(L) + "\n")

    # ---- note for Henrik (one set of figures: adjusted, with the adjustments explained below)
    stale = [f["value"][:10] for f in wk_find if f["check_id"] == "T05"]
    N = [f"Subject: For Henrik, via Nadia: Solvo pilot, week {week} quick figures", "To:", "",
         "Hi Nadia,", "",
         f"Below is a short note for Henrik with the week {week} figures. Could you pass it on, please? These are quick figures, ahead of our full weekly review, "
         "and the definitions are still proposed, to be agreed with Halden. Team totals only.", "", "Thank you,", "Julia", "", "---", "",
         "Dear Henrik,", "", f"Here are the figures for pilot week {week} ({span}) and for the pilot to date.", "", table(figs, week), ""]
    m = g("week", "margin_on_accepted")
    pts = []
    if m and m["denominator"] not in ("", "0"):
        pts.append(f"Margin on accepted recommendations was {float(m['value']):.1f}% this week, against the 3% target.")
    if stale:
        pts.append(f"The booking data was late on {pl(len(stale), 'day')} this week ({', '.join(nice_date(x) for x in stale)}).")
    pts.append("No target has been set for regular active use, and key accounts cannot be measured from the weekly file yet.")
    N += ["- " + p for p in pts]
    if wk_wins:
        N += ["", "**Wins this week**", ""] + [f"- {w_['win']} ({w_['who']})" for w_ in wk_wins[:3]]
    N += ["", "**How these figures were adjusted**", "", "The figures cover pricers who have access to the tool, on their working days, when the booking data was fresh. To get there we left out:", ""]
    N += [f"- {x['adjustment']}: {pl(x['rows_this_week'], 'row')} this week, {x['rows_pilot_to_date']} in the pilot to date. {x['why']}." for x in adj if x["adjustment"] != "Rows kept for the figures"]
    kept = adj[-1]
    N += ["", f"That leaves {kept['rows_this_week']} rows this week and {kept['rows_pilot_to_date']} in the pilot to date ({kept['who_or_when']}).",
          "", "The full weekly report follows once the review is done.", "", "With thanks,", "Julia", "", f"Draft only. Not sent. {LABEL}."]
    open(f"{qo}/note_for_henrik.md", "w", encoding="utf-8").write("\n".join(N) + "\n")

    print(json.dumps({"status": "done", "week": week, "data_alerts_this_week": len(wk_find), "overall_health": hl[0][1], "wins_this_week": len(wk_wins), "chase_items_open": len(open_chase), "from_meetings": from_meet, "overdue": overdue,
                      "meeting_evidence_applied": evidence_given, "script_version": res["script_version"], "quick_version": QUICK_VERSION}, indent=1))


if __name__ == "__main__":
    main()
