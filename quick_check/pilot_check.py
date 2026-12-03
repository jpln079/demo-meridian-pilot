#!/usr/bin/env python3
"""Weekly pilot data check: gate, treatment rules, data checks and headline figures.

Built from rulebook version 3 (T01-T07, D01-D25 with D12, D13 and D17 retired, G01-G07). Standard library only.
The script never edits an original file. It rebuilds the working copy and every
figure from the stored originals each time, so the same inputs always give the
same outputs.

Usage:
  pilot_check.py run --state DIR --file WEEK.csv [--as-week N]
  pilot_check.py recompute --state DIR
"""
import argparse
import csv
import json
import os
import re
import shutil
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

SCRIPT_VERSION = "1.5"
RULEBOOK_VERSION = 5

HEADER = ["date", "pilot_week", "user_id", "user_name", "role", "location", "logged_in", "minutes_active",
          "recs_shown", "recs_accepted", "recs_overridden", "recs_ignored", "avg_override_vs_rec_usd_per_feu",
          "accepted_margin_vs_baseline_pct", "feed_age_hours"]
NUMERIC = HEADER[6:]
PILOT_START, PILOT_END = date(2026, 10, 5), date(2026, 12, 25)
DATE_FORMATS = ["%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d-%m-%Y", "%m-%d-%Y", "%d.%m.%Y", "%Y/%m/%d",
                "%d %b %Y", "%d-%b-%Y", "%d %B %Y"]
DOCUMENTED_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PLACEHOLDERS = {"tbc", "tbd", "n/a", "na", "none", "null", "-", "?", "xx"}
MARGIN_TARGET = 3.0


class GateStop(Exception):
    def __init__(self, reason, detail):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


# ----------------------------------------------------------------- helpers
def week_of(d):
    return (d - PILOT_START).days // 7 + 1


def candidates(text):
    out = set()
    for f in DATE_FORMATS:
        try:
            out.add(datetime.strptime(text.strip(), f).date())
        except ValueError:
            pass
    return out


def read_date(text, expected_week):
    """T06. Return (date or None, note)."""
    cands = candidates(text)
    good = [d for d in cands if PILOT_START <= d <= PILOT_END and d.weekday() < 5 and week_of(d) == expected_week]
    if len(good) == 1:
        return good[0], ""
    if not cands:
        return None, "not a date"
    if any(d.weekday() >= 5 for d in cands):
        return None, "weekend"
    if not any(PILOT_START <= d <= PILOT_END for d in cands):
        return None, "outside pilot"
    return None, "does not fit the expected week" if not good else "ambiguous"


def num(text):
    """Return (value or None, problem or None). A blank is None, never zero."""
    if text is None or text == "":
        return None, None
    if text != text.strip():
        return num(text.strip())[0], "stray space"
    try:
        return float(text), None
    except ValueError:
        return None, "text in a number column"


def round_half_up(x):
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([r.get(h, "") if isinstance(r, dict) else "" for h in header])


def iso(d):
    return d.isoformat() if d else ""


def simulated_run_date(week):
    return PILOT_START + timedelta(days=7 * week)


# ----------------------------------------------------------------- loading
def load_original(path):
    """Read a weekly file as text. Returns (header list, list of (line_no, raw_line, fields))."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    lines = text.replace("\r\n", "\n").rstrip("\n").split("\n")
    header = next(csv.reader([lines[0]]))
    rows = []
    for i, ln in enumerate(lines[1:], start=2):
        rows.append((i, ln, next(csv.reader([ln])) if ln else []))
    return header, rows


def load_state(state):
    def p(name):
        return os.path.join(state, name)
    users = {r["user_id"]: r for r in read_csv(p("user_reference.csv"))}
    holidays = defaultdict(set)
    for r in read_csv(p("holiday_table.csv")):
        if r.get("date") and r.get("verified", "yes").lower().startswith("y"):
            holidays[r["office"]].add(r["date"])
    evidence = read_csv(p("evidence.csv"))
    stake = {r["name"]: r["role"] for r in read_csv(p("stakeholders.csv"))}
    proc_path = p("processed.json")
    processed = json.load(open(proc_path)) if os.path.exists(proc_path) else []
    return users, holidays, evidence, stake, processed


# ----------------------------------------------------------------- gate
def gate(path, users, processed, state, as_week=None):
    header, rows = load_original(path)
    if header != HEADER:
        missing = [h for h in HEADER if h not in header]
        extra = [h for h in header if h not in HEADER]
        raise GateStop("header differs from the column definitions (D20)",
                       {"missing": missing, "unexpected": extra, "order_changed": not missing and not extra})
    weeks = Counter(f[1] for _, _, f in rows if len(f) == len(HEADER))
    label = weeks.most_common(1)[0][0] if weeks else ""
    try:
        file_week = int(label)
    except ValueError:
        raise GateStop("pilot_week is not a number (D19)", {"pilot_week": label})
    done = sorted(p["week"] for p in processed)
    due = (done[-1] + 1) if done else 1
    week = as_week or file_week
    if file_week > 12 and not as_week:
        raise GateStop("week number above 12 (D19)", {"pilot_week": file_week})
    unknown = sorted({f[2] for _, _, f in rows if len(f) == len(HEADER) and f[2] and f[2] not in users})
    if unknown:
        detail = []
        names = {u["name"].lower(): uid for uid, u in users.items()}
        for uid in unknown:
            f = next(f for _, _, f in rows if len(f) == len(HEADER) and f[2] == uid)
            match = names.get(f[3].strip().lower())
            detail.append({"user_id": uid, "name": f[3], "role": f[4], "location": f[5],
                           "view": f"likely a typo for {match}" if match else "likely a new user"})
        raise GateStop("user ID not in the user reference table", {"users": detail})
    if week in done and not as_week:
        prior = next(p for p in processed if p["week"] == week)
        _, old = load_original(os.path.join(state, "originals", prior["file"]))
        oldmap = {(f[0], f[2]): f for _, _, f in old if len(f) == len(HEADER)}
        diffs = []
        for line, _, f in rows:
            if len(f) != len(HEADER):
                continue
            o = oldmap.get((f[0], f[2]))
            if o and o != f:
                for h, a, b in zip(HEADER, o, f):
                    if a != b:
                        diffs.append({"line": line, "user_id": f[2], "date": f[0], "column": h, "earlier": a, "now": b})
        raise GateStop("week already processed: overlap with an earlier week (D18)",
                       {"week": week, "restated_values": diffs})
    if week > due and not as_week:
        dates = sorted({d for _, _, f in rows if len(f) == len(HEADER) for d in candidates(f[0])
                        if PILOT_START <= d <= PILOT_END and d.weekday() < 5})
        dw = Counter(week_of(d) for d in dates)
        view = "likely mislabelled" if dw and dw.most_common(1)[0][0] == due else "likely a real skipped week"
        raise GateStop("week is later than the next one due",
                       {"week_due": due, "week_found": week, "weeks_the_dates_fit": dict(dw), "view": view})
    return week


# ----------------------------------------------------------------- build
def build(state, processed, users, holidays, evidence, stake):
    """Rebuild the working copy, findings and figures from the stored originals."""
    rows, findings, changes, awaiting = [], [], [], []

    def find(check, week, r, value, desc, conf="definite"):
        findings.append({"finding_id": f"{check}-W{week}", "week": week, "check_id": check,
                         "source_file": r["source_file"] if r else "", "source_line": r["source_line"] if r else "",
                         "value": value, "description": desc, "confidence": conf})

    def change(r, column, original, new, rule, evid):
        changes.append({"week": r["week"], "source_file": r["source_file"], "source_line": r["source_line"],
                        "column": column, "original_value": original, "new_value_or_flag": new, "rule": rule,
                        "evidence": evid, "simulated_run_date": iso(simulated_run_date(r["week"])),
                        "real_date": date.today().isoformat()})

    ev = defaultdict(list)
    for e in evidence:
        if not e.get("user_id") or not e.get("start_date"):
            continue
        d0 = date.fromisoformat(e["start_date"])
        d1 = date.fromisoformat(e.get("end_date") or e["start_date"])
        while d0 <= d1:
            ev[(e["user_id"], d0)].append(e)
            d0 += timedelta(days=1)

    for p in sorted(processed, key=lambda x: x["week"]):
        week, fname = p["week"], p["file"]
        _, orig = load_original(os.path.join(state, "originals", fname))
        seen_lines = {}
        fmt_first, fmts = None, set()
        for line, raw, f in orig:
            r = {"week": week, "source_file": fname, "source_line": line, "raw": raw}
            if len(f) != len(HEADER) or not f[2] or f[2].strip().lower() in ("total", "totals", "note", "notes"):
                r.update({h: (f[i] if i < len(f) else "") for i, h in enumerate(HEADER)})
                r["left_out_because"], r["rule"], r["junk"] = "not a data row", "D24", True
                find("D24", week, r, raw[:60], "A totals, notes or malformed row in the data")
                rows.append(r)
                continue
            r.update(dict(zip(HEADER, f)))
            r["junk"] = False
            for h in NUMERIC:
                v, prob = num(r[h])
                r["n_" + h] = v
                if prob:
                    find("D24", week, r, f"{h}={r[h]!r}", f"{prob.capitalize()} in {h}")
                elif r[h].strip().lower() in PLACEHOLDERS:
                    find("D24", week, r, f"{h}={r[h]!r}", f"Placeholder word in {h}")
            r["n_pilot_week"] = num(r["pilot_week"])[0]
            for h in ("user_id", "user_name", "role", "location", "date"):
                if r[h] != r[h].strip():
                    find("D24", week, r, f"{h}={r[h]!r}", f"Stray space in {h}")
            # T06 dates
            d, note = read_date(r["date"], week)
            r["d"] = d
            r["clean_date"] = iso(d)
            if d is None:
                if note == "weekend":
                    find("D22", week, r, r["date"], "Weekend date")
                elif note == "outside pilot":
                    find("D19", week, r, r["date"], "Date outside 5 October to 25 December 2026")
                else:
                    find("D21", week, r, r["date"], f"Date {note}: week label and date do not agree")
                r["left_out_because"], r["rule"] = "date could not be resolved", "T06"
                awaiting.append({"week": week, "case": "A date that cannot be resolved",
                                 "detail": f"{fname} line {line}: {r['date']!r} ({note})",
                                 "default_applied": "In the as-supplied figures; left out of the rule-adjusted figures"})
            else:
                change(r, "clean_date", r["date"], iso(d), "T06", "pilot calendar")
            if not DOCUMENTED_DATE.match(r["date"].strip()):
                fmt_first = fmt_first or r
            fmts.add(re.sub(r"\d", "9", r["date"].strip()))
            # T07 exact duplicates
            if raw in seen_lines:
                r["duplicate_flag"] = f"duplicate of line {seen_lines[raw]}"
                r["left_out_because"], r["rule"] = "exact duplicate row", "T07"
                find("D01", week, r, f"same as line {seen_lines[raw]}", "Exact duplicate row")
                change(r, "duplicate_flag", "", r["duplicate_flag"], "T07", "identical in every column")
            else:
                seen_lines[raw] = line
            rows.append(r)
        if fmt_first:
            find("D04", week, fmt_first, fmt_first["date"],
                 "Date format differs from the documented YYYY-MM-DD" + ("; more than one format in the file" if len(fmts) > 1 else ""))

    data = [r for r in rows if not r["junk"]]

    # D01 second part: same user and date, different values
    by_ud = defaultdict(list)
    for r in data:
        if not r.get("duplicate_flag") and r["d"]:
            by_ud[(r["user_id"], r["d"])].append(r)
    for (uid, d), rs in by_ud.items():
        if len(rs) > 1:
            for r in rs:
                r["left_out_because"], r["rule"], r["conflict"] = "two rows for one user and date", "D01", True
                find("D01", r["week"], r, f"{uid} {iso(d)}", "Two rows for one user on one date with different values", "needs checking")
            awaiting.append({"week": rs[0]["week"], "case": "Two rows for one user and date with different values",
                             "detail": f"{uid} {iso(d)}: lines {', '.join(str(r['source_line']) for r in rs)}",
                             "default_applied": "Both in the as-supplied figures; both left out of the rule-adjusted figures"})

    # day status, stale flag, base
    for r in data:
        u = users[r["user_id"]]
        r["pricer"] = u["type"].strip().lower() == "pricer"
        r["office"] = u["office"]
        li = r["n_logged_in"]
        d = r["d"]
        r["feed_rounded"] = round_half_up(r["n_feed_age_hours"]) if r["n_feed_age_hours"] is not None else None
        r["stale"] = r["feed_rounded"] is not None and r["feed_rounded"] > 24
        access = u.get("access_start_date", "").strip()
        has_access = bool(access) and (d is None or date.fromisoformat(access) <= d)
        status = ""
        if li == 1:
            status = 1
            if r["pricer"] and not has_access:
                awaiting.append({"week": r["week"], "case": "First login by a user with no access date",
                                 "detail": f"{r['user_id']} logged in on {iso(d)} ({r['source_file']} line {r['source_line']})",
                                 "default_applied": "Counted as logged in. Access start date proposed for the user reference table"})
        elif r["pricer"] and not has_access:
            status = 3
        elif d and ev.get((r["user_id"], d)):
            e = ev[(r["user_id"], d)][0]
            status = 2
            r["evidence"] = f"{e.get('kind', '')}: {e.get('source', '')}"
            if e.get("kind") == "training":
                find("D14", r["week"], r, "logged_in=0", f"Training day with no login ({e.get('source', '')}). Coded 2 under T03")
        else:
            status = 0
        r["day_status"] = status
        hol = d and iso(d) in holidays.get(r["office"], set())
        if hol and li == 1:
            find("D11", r["week"], r, "logged_in=1", f"Activity on a public holiday for the {r['office']} office")
        if hol and status == 0 and r["pricer"] and not r.get("duplicate_flag"):
            r["pending_absence"] = True
            awaiting.append({"week": r["week"], "case": "Possible absence, please confirm",
                             "detail": f"{u['name']} ({r['user_id']}): no login on {iso(d)}, a public holiday for {r['office']} ({r['source_file']} line {r['source_line']})",
                             "default_applied": "The day stays a working day and counts"})
        if "left_out_because" not in r:
            if not r["pricer"]:
                r["left_out_because"], r["rule"] = "viewer", "T02"
            elif status == 3:
                r["left_out_because"], r["rule"] = "no access", "T04"
            elif status == 2:
                r["left_out_because"], r["rule"] = "known absence", "T03"
            elif r["stale"]:
                r["left_out_because"], r["rule"] = "stale data", "T05"
        if r.get("left_out_because") and r.get("rule") in ("T02", "T03", "T04", "T05"):
            change(r, "left_out_because", "", r["left_out_because"], r["rule"], r.get("evidence", ""))
        r["counted"] = "left_out_because" not in r
        if r["feed_rounded"] == 24 and r["counted"] and (r["n_recs_accepted"] or 0) > 0 \
                and r["n_accepted_margin_vs_baseline_pct"] is not None and r["n_accepted_margin_vs_baseline_pct"] < MARGIN_TARGET:
            find("T05", r["week"], r, f"margin={r['accepted_margin_vs_baseline_pct']}",
                 "Feed age exactly 24 hours and margin below 3% on this row")

    weeks = sorted({r["week"] for r in data})
    run_checks(data, weeks, users, stake, find)
    figures = build_figures(data, weeks, users)
    # D25 needs the weekly figures
    wk_margin = {f["week"]: f["value"] for f in figures
                 if f["scope"] == "week" and f["basis"] == "rule-adjusted" and f["measure"] == "margin_on_accepted" and f["value"] != ""}
    for w in weeks:
        if w - 1 in wk_margin and w in wk_margin and abs(wk_margin[w] - wk_margin[w - 1]) >= 2:
            find("D25", w, None, f"{wk_margin[w - 1]:.2f} to {wk_margin[w]:.2f}",
                 "Weekly margin on accepted moved by 2 points or more from the week before", "needs checking")
    return rows, data, findings, changes, awaiting, figures


# ----------------------------------------------------------------- data checks
def run_checks(data, weeks, users, stake, find):
    live = [r for r in data if not r.get("duplicate_flag")]
    # D02 name spellings
    names = defaultdict(Counter)
    for r in live:
        names[r["user_id"]][r["user_name"]] += 1
    for uid, c in names.items():
        if len(c) > 1:
            usual = c.most_common(1)[0][0]
            for r in live:
                if r["user_id"] == uid and r["user_name"] != usual:
                    find("D02", r["week"], r, r["user_name"], f"Name spelling differs from the usual '{usual}' for {uid}")
    by_week = defaultdict(list)
    for r in live:
        by_week[r["week"]].append(r)
    roles_seen = set()
    d07_last = None
    d09_seen = set()
    d15_last = {}
    for w in weeks:
        rs = by_week[w]
        d08 = defaultdict(list)
        for r in rs:
            li = r["n_logged_in"]
            sh, ac, ov, ig = (r["n_recs_shown"], r["n_recs_accepted"], r["n_recs_overridden"], r["n_recs_ignored"])
            # D03
            if li == 1 and r["minutes_active"].strip() == "":
                find("D03", w, r, "minutes_active blank", "Blank minutes on a day the user logged in")
            # D08 (collected here, reported once per pricer per week below)
            if sh and ov is not None and r["n_minutes_active"] is not None and ov / sh >= 0.8 and r["n_minutes_active"] / sh < 1:
                d08[r["user_id"]].append(r)
            # D21
            if None not in (sh, ac, ov, ig) and sh != ac + ov + ig:
                find("D21", w, r, f"shown={r['recs_shown']} accepted={r['recs_accepted']} overridden={r['recs_overridden']} ignored={r['recs_ignored']}",
                     "The three outcomes do not add up to recommendations shown")
            if li == 0 and any((r["n_" + h] or 0) > 0 for h in ("minutes_active", "recs_shown", "recs_accepted", "recs_overridden", "recs_ignored")):
                find("D21", w, r, "logged_in=0 with activity", "Activity on a row marked not logged in")
            if r["d"] and r["n_pilot_week"] is not None and week_of(r["d"]) != int(r["n_pilot_week"]):
                find("D21", w, r, f"pilot_week={r['pilot_week']} date={r['date']}", "Week label does not match the date")
            # D23
            m, g = r["accepted_margin_vs_baseline_pct"].strip(), r["avg_override_vs_rec_usd_per_feu"].strip()
            if ac == 0 and m != "":
                find("D23", w, r, f"margin={m} with nothing accepted", "Margin should be blank when nothing was accepted")
            if ac and ac > 0 and m == "":
                find("D23", w, r, "margin blank with accepts", "Margin is blank although recommendations were accepted")
            if ov == 0 and g != "":
                find("D23", w, r, f"gap={g} with nothing overridden", "Override gap should be blank when nothing was overridden")
            if ov and ov > 0 and g == "":
                find("D23", w, r, "gap blank with overrides", "Override gap is blank although recommendations were overridden")
            if li == 1 and sh == 0:
                find("D23", w, r, "logged in, zero shown", "Logged-in day with zero recommendations shown")
        for uid, drs in d08.items():
            find("D08", w, drs[0], f"{uid}: " + "; ".join(f"line {x['source_line']}: {int(x['n_recs_overridden'])} of {int(x['n_recs_shown'])} overridden in {x['minutes_active']} minutes" for x in drs),
                 f"Near-blanket overriding in very little time on {len(drs)} day(s) this week", "likely")
        # D21 row count
        dates = {r["d"] for r in rs if r["d"]}
        expect = len(users) * len(dates)
        dated = [r for r in rs if r["d"]]
        if dates and len(dated) != expect:
            find("D21", w, None, f"{len(dated)} rows, expected {expect}", "Row count is not users times working days")
        present = {r["user_id"] for r in rs}
        for uid in users:
            if uid not in present:
                find("D21", w, None, uid, f"User {uid} is in the user reference table but has no rows this week", "needs checking")
        # D05, D06 roles
        roles = {}
        for r in rs:
            roles.setdefault((r["user_id"], r["role"]), r)
        norm = lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower()).split()
        d05 = []
        for (uid, role), r in roles.items():
            name = users[uid]["name"]
            if name in stake and norm(stake[name]) != norm(role) and (uid, role) not in roles_seen:
                d05.append((uid, role, stake[name], r))
        if d05:
            find("D05", w, d05[0][3], "; ".join(f"{u} (line {r['source_line']}): file '{ro}' | stakeholder list '{st}'" for u, ro, st, r in d05),
                 f"Job title differs from the stakeholder list for {len(d05)} user(s): " + ", ".join(u for u, _, _, _ in d05))
        distinct = {}
        for (uid, role), r in roles.items():
            distinct.setdefault(role, r)
        small = {"of", "and", "the", "for", "to", "in", "a"}
        title = lambda s: all(w_[0].isupper() for w_ in re.findall(r"[A-Za-z]+", s) if w_.lower() not in small)
        any_title = any(title(x) for x in distinct)
        d06 = []
        for role, r in distinct.items():
            if role in roles_seen:
                continue
            probs = []
            if any_title and not title(role):
                probs.append("capitalisation")
            if re.search(r"\s-\s|\s{2,}|–|—", role):
                probs.append("punctuation or spacing")
            if probs:
                d06.append((role, probs, r))
        if d06:
            find("D06", w, d06[0][2], "; ".join(f"'{ro}' (line {r['source_line']}: {', '.join(pr)})" for ro, pr, r in d06),
                 f"Inconsistent role text in {len(d06)} role label(s)")
        roles_seen |= set(distinct) | set(roles)
        # D07 feed age
        feeds = defaultdict(set)
        for r in rs:
            if r["d"] and r["feed_rounded"] is not None:
                feeds[r["d"]].add(r["feed_rounded"])
        differ = {d: v for d, v in feeds.items() if len(v) > 1}
        spread = max(max(v) - min(v) for v in differ.values()) if differ else 0
        if differ and (d07_last is None or abs(spread - d07_last) >= 2):
            d07_last = spread
            find("D07", w, None, f"{len(differ)} of {len(feeds)} days, up to {max(max(v) - min(v) for v in differ.values())} hours",
                 "Feed age differed between users on the same day", "needs checking")
        for d, v in differ.items():
            if min(v) <= 24 < max(v):
                r0 = next(r for r in rs if r["d"] == d)
                find("D07", w, r0, f"{iso(d)}: {sorted(v)}", "Feed age crosses the 24-hour line on one day: stale for some users, fresh for others", "definite")
        # D09 round override gaps
        gaps = defaultdict(list)
        for r in rs:
            if r["n_avg_override_vs_rec_usd_per_feu"] is not None:
                gaps[r["user_id"]].append(r)
        d09_new, d09_stop = [], []
        for uid, grs in gaps.items():
            if len(grs) < 3:
                continue
            round5 = all(x["n_avg_override_vs_rec_usd_per_feu"] % 5 == 0 for x in grs)
            if round5 and uid not in d09_seen:
                d09_seen.add(uid)
                d09_new.append((uid, grs))
            elif not round5 and uid in d09_seen:
                d09_seen.discard(uid)
                d09_stop.append((uid, grs))
        for lst, text in ((d09_new, "Every override gap this week is a multiple of 5 USD for: "),
                          (d09_stop, "The round-number pattern in override gaps has stopped for: ")):
            if lst:
                find("D09", w, lst[0][1][0], "; ".join(f"{u}: " + ", ".join(x["avg_override_vs_rec_usd_per_feu"] for x in g) for u, g in lst),
                     text + ", ".join(u for u, _ in lst), "needs checking")
        # T05 stale-data days: one flag per stale date (D12 and D17 are retired)
        for d in sorted({r["d"] for r in rs if r["stale"] and r["d"]}):
            day = [r for r in rs if r["d"] == d and r["stale"]]
            left = sum(1 for r in day if r.get("rule") == "T05")
            find("T05", w, day[0], f"{iso(d)}: feed age {max(r['feed_rounded'] for r in day)} hours",
                 f"Stale-data day. {left} pricer rows left out of the rule-adjusted figures")
        # D15 share of accepted: one line each week while the running total (or the week) is above half
        def share_of(pool):
            tot = sum(r["n_recs_accepted"] or 0 for r in pool)
            per = Counter()
            for r in pool:
                per[r["user_id"]] += r["n_recs_accepted"] or 0
            if not tot:
                return None
            uid, v = per.most_common(1)[0]
            return uid, int(v), int(tot), v / tot
        ptd, wk = share_of([r for r in live if r["week"] <= w and r["counted"]]), share_of([r for r in rs if r["counted"]])
        if (ptd and ptd[3] > 0.5) or (wk and wk[3] > 0.5):
            parts = []
            if ptd:
                parts.append(f"pilot to date {ptd[0]}: {ptd[1]} of {ptd[2]} ({ptd[3]:.0%})")
            if wk:
                parts.append(f"this week {wk[0]}: {wk[1]} of {wk[2]} ({wk[3]:.0%})")
            find("D15", w, None, "; ".join(parts), "One person made more than half of all accepted recommendations (rule-adjusted base, the same as the pricer statistics)")
        # D26 adoption count resting on a borderline pricer: one line a week
        d26 = []
        for scope, pool in (("week", rs), ("pilot to date", [r for r in live if r["week"] <= w])):
            for uid in sorted({r["user_id"] for r in pool if r["pricer"]}):
                mine = [r for r in pool if r["user_id"] == uid and r["counted"] and not (r["n_logged_in"] == 1 and r["n_recs_shown"] == 0)]
                wd = len(mine)
                if not wd:
                    continue
                act = sum(1 for r in mine if r["n_logged_in"] == 1 and (r["n_recs_accepted"] or 0) + (r["n_recs_overridden"] or 0) > 0)
                pend = sum(1 for r in mine if r.get("pending_absence"))
                flips = pend and wd - pend > 0 and (act * 2 > wd) != (act * 2 > wd - pend)
                if act * 2 == wd or flips:
                    txt = f"{uid}, {scope}: active on {act} of {wd} working days"
                    if act * 2 == wd:
                        txt += " (exactly half, so not counted as adopting)"
                    if flips:
                        txt += f"; would be {act} of {wd - pend} and change status if the {pend} day(s) awaiting a decision were coded as absence"
                    d26.append(txt)
        if d26:
            find("D26", w, None, "; ".join(d26), "The count of pricers adopting rests on a borderline pricer", "needs checking")
        # D16 ranges against earlier weeks (not run in week 1)
        earlier = [r for r in live if r["week"] < w and not r["stale"] and r["n_logged_in"] == 1]
        if earlier:
            for h in ("minutes_active", "recs_shown", "avg_override_vs_rec_usd_per_feu", "accepted_margin_vs_baseline_pct"):
                vals = [r["n_" + h] for r in earlier if r["n_" + h] is not None]
                if not vals:
                    continue
                lo, hi = min(vals), max(vals)
                pad = (hi - lo) * 0.25
                for r in rs:
                    v = r["n_" + h]
                    if v is not None and not r["stale"] and r["n_logged_in"] == 1 and not (lo - pad <= v <= hi + pad):
                        find("D16", w, r, f"{h}={r[h]} (earlier weeks: {lo:g} to {hi:g})",
                             "Value outside the range seen in earlier weeks: possible unit or scale change", "needs checking")
    # D10 repeated number patterns, pilot to date, pricers only
    pat = defaultdict(list)
    for r in live:
        if r["pricer"] and r["n_logged_in"] == 1 and r["n_recs_shown"]:
            pat[(r["user_id"], r["recs_shown"], r["recs_accepted"], r["recs_overridden"], r["recs_ignored"])].append(r)
    d10 = defaultdict(list)
    for key, rs in pat.items():
        if len(rs) > 1:
            d10[rs[-1]["week"]].append((key, rs, len({r["minutes_active"] for r in rs}) == 1))
    for wk_, items in d10.items():
        any_min = any(sm for _, _, sm in items)
        find("D10", wk_, items[0][1][-1],
             " | ".join(f"{key[0]} shown={key[1]} accepted={key[2]} overridden={key[3]} ignored={key[4]} on " +
                        ", ".join(f"{iso(r['d'])} ({r['source_file']} line {r['source_line']})" for r in rs) +
                        ("; minutes match too" if sm else "") for key, rs, sm in items),
             f"The same counts for one pricer on more than one day: {len(items)} pattern(s)",
             "likely" if any_min else "needs checking")


# ----------------------------------------------------------------- figures
def build_figures(data, weeks, users):
    out = []

    def add(week, scope, basis, measure, uid, numer, denom, value=None):
        if value is None:
            value = (numer / denom) if denom else ""
        out.append({"week": week, "scope": scope, "basis": basis, "measure": measure, "user_id": uid,
                    "numerator": numer, "denominator": denom, "value": value,
                    "script_version": SCRIPT_VERSION, "rulebook_version": RULEBOOK_VERSION})

    def s(rs, h):
        return sum(r["n_" + h] or 0 for r in rs)

    def adoption(rs, uids):
        yes = elig = 0
        per = {}
        for uid in uids:
            mine = [r for r in rs if r["user_id"] == uid and not (r["n_logged_in"] == 1 and r["n_recs_shown"] == 0)]
            wd = len(mine)
            act = sum(1 for r in mine if r["n_logged_in"] == 1 and (r["n_recs_accepted"] or 0) + (r["n_recs_overridden"] or 0) > 0)
            li = sum(1 for r in mine if r["n_logged_in"] == 1)
            per[uid] = (act, wd, li)
            if wd:
                elig += 1
                yes += act * 2 > wd
        return yes, elig, per

    desk_head = {uid for uid, u in users.items() if "desk head" in (u.get("notes") or "").lower()}
    pricers = [uid for uid, u in users.items() if u["type"].strip().lower() == "pricer"]
    for w in weeks:
        for scope, sel in (("week", lambda r: r["week"] == w), ("pilot to date", lambda r: r["week"] <= w)):
            for basis in ("as supplied", "rule-adjusted"):
                rs = [r for r in data if sel(r) and (basis == "as supplied" or r["counted"])]
                n = len(rs)
                li = s(rs, "logged_in")
                sh, ac, ov, ig = s(rs, "recs_shown"), s(rs, "recs_accepted"), s(rs, "recs_overridden"), s(rs, "recs_ignored")
                add(w, scope, basis, "days_counted", "", n, "", n)
                add(w, scope, basis, "login_rate", "", li, n)
                add(w, scope, basis, "accepted_ignored_in_base", "", ac, sh)
                add(w, scope, basis, "accepted_ignored_left_out", "", ac, ac + ov)
                add(w, scope, basis, "overridden_ignored_in_base", "", ov, sh)
                add(w, scope, basis, "overridden_ignored_left_out", "", ov, ac + ov)
                add(w, scope, basis, "ignored", "", ig, sh)
                mr = [r for r in rs if r["n_accepted_margin_vs_baseline_pct"] is not None and (r["n_recs_accepted"] or 0) > 0]
                mden = s(mr, "recs_accepted")
                add(w, scope, basis, "margin_on_accepted", "", round(sum(r["n_accepted_margin_vs_baseline_pct"] * r["n_recs_accepted"] for r in mr), 6), mden)
                gr = [r for r in rs if r["n_avg_override_vs_rec_usd_per_feu"] is not None and (r["n_recs_overridden"] or 0) > 0]
                gden = s(gr, "recs_overridden")
                add(w, scope, basis, "avg_override_gap", "", round(sum(r["n_avg_override_vs_rec_usd_per_feu"] * r["n_recs_overridden"] for r in gr), 6), gden)
                stale_days = len({r["d"] for r in data if sel(r) and r["stale"] and r["d"]})
                add(w, scope, basis, "stale_days", "", stale_days, "", stale_days)
                uids = sorted(users) if basis == "as supplied" else pricers
                yes, elig, per = adoption(rs, uids)
                add(w, scope, basis, "pricers_adopting", "", yes, elig, f"{yes} of {elig}")
                for uid in uids:
                    act, wd, logins = per[uid]
                    if wd or basis == "as supplied":
                        add(w, scope, basis, "login_days_pct", uid, logins, wd)
                        add(w, scope, basis, "active_days", uid, act, wd, "adopting" if wd and act * 2 > wd else "not adopting")
                if basis == "rule-adjusted" and desk_head:
                    ex = [r for r in rs if r["user_id"] not in desk_head]
                    add(w, scope, basis, "accepted_ignored_in_base_excl_desk_head", "", s(ex, "recs_accepted"), s(ex, "recs_shown"))
                    add(w, scope, basis, "overridden_ignored_in_base_excl_desk_head", "", s(ex, "recs_overridden"), s(ex, "recs_shown"))
    return out


# ----------------------------------------------------------------- outputs
def pricer_views(data, users, findings):
    daily, stats = [], []
    pr = [r for r in data if r["pricer"] and not r.get("duplicate_flag") and r["d"]]
    for r in sorted(pr, key=lambda x: (x["d"], x["user_id"])):
        sh = r["n_recs_shown"] or 0
        g = r["n_avg_override_vs_rec_usd_per_feu"]
        share = lambda h: (f"{(r['n_' + h] or 0) / sh:.4f}" if sh else "")
        daily.append({"week": r["week"], "date": iso(r["d"]), "weekday": r["d"].strftime("%A"), "user_id": r["user_id"],
                      "pricer": users[r["user_id"]]["name"], "day_status": r["day_status"],
                      "feed": "stale" if r["stale"] else "fresh", "recs_shown": r["recs_shown"],
                      "recs_accepted": r["recs_accepted"], "recs_overridden": r["recs_overridden"],
                      "recs_ignored": r["recs_ignored"], "accepted_share_of_shown": share("recs_accepted"),
                      "overridden_share_of_shown": share("recs_overridden"), "ignored_share_of_shown": share("recs_ignored"),
                      "avg_override_gap_usd_per_feu": r["avg_override_vs_rec_usd_per_feu"],
                      "gap_direction": "" if g is None else ("priced lower" if g < 0 else "priced higher" if g > 0 else "same"),
                      "minutes_active": r["minutes_active"],
                      "minutes_per_recommendation": f"{r['n_minutes_active'] / sh:.2f}" if sh and r["n_minutes_active"] is not None else "",
                      "margin_on_accepted_pct": r["accepted_margin_vs_baseline_pct"], "outcome": "not available in the data"})
    weeks = sorted({r["week"] for r in pr})
    fired = defaultdict(set)
    for f in findings:
        if f["check_id"] in ("D04", "D06", "D07", "D25", "T05"):
            continue  # file-level or day-level checks are not about one pricer
        # every user the finding names; if it names none, the user on its source line
        uids = set(re.findall(r"\bU\d{2}\b", str(f["value"]) + " " + str(f["description"])))
        if not uids and f["source_line"] != "":
            uids = {r["user_id"] for r in data if r["source_file"] == f["source_file"] and r["source_line"] == f["source_line"]}
        for uid in uids:
            fired[(f["week"], uid)].add(f["check_id"])
    for w in weeks:
        for scope, sel in (("week", lambda r: r["week"] == w), ("pilot to date", lambda r: r["week"] <= w)):
            allacc = sum(r["n_recs_accepted"] or 0 for r in pr if sel(r) and r["counted"])
            for uid in sorted({r["user_id"] for r in pr}):
                rs = [r for r in pr if sel(r) and r["user_id"] == uid and r["counted"]]
                if not rs:
                    continue
                wd = len(rs)
                li = sum(1 for r in rs if r["n_logged_in"] == 1)
                act = sum(1 for r in rs if r["n_logged_in"] == 1 and (r["n_recs_accepted"] or 0) + (r["n_recs_overridden"] or 0) > 0)
                sh = sum(r["n_recs_shown"] or 0 for r in rs)
                ac = sum(r["n_recs_accepted"] or 0 for r in rs)
                ov = sum(r["n_recs_overridden"] or 0 for r in rs)
                ig = sum(r["n_recs_ignored"] or 0 for r in rs)
                gr = [r for r in rs if r["n_avg_override_vs_rec_usd_per_feu"] is not None and (r["n_recs_overridden"] or 0) > 0]
                gden = sum(r["n_recs_overridden"] for r in gr)
                checks = sorted(set().union(*[fired[(x, uid)] for x in weeks if (x == w if scope == "week" else x <= w)]))
                stats.append({"week": w, "scope": scope, "user_id": uid, "pricer": users[uid]["name"], "days_worked": wd,
                              "days_logged_in": li, "login_days_pct": f"{li / wd:.4f}", "active_days": act,
                              "adopting": "yes" if act * 2 > wd else "no", "recs_shown": int(sh),
                              "accepted_share_of_shown": f"{ac / sh:.4f}" if sh else "",
                              "overridden_share_of_shown": f"{ov / sh:.4f}" if sh else "",
                              "ignored_share_of_shown": f"{ig / sh:.4f}" if sh else "",
                              "accepted_share_ignored_left_out": f"{ac / (ac + ov):.4f}" if ac + ov else "",
                              "avg_override_gap_weighted": f"{sum(r['n_avg_override_vs_rec_usd_per_feu'] * r['n_recs_overridden'] for r in gr) / gden:.1f}" if gden else "",
                              "share_of_all_accepted": f"{ac / allacc:.4f}" if allacc else "",
                              "checks_fired": ", ".join(checks), "observations": ""})
    return daily, stats


def write_outputs(state, rows, data, findings, changes, awaiting, figures, users):
    out = os.path.join(state, "out")
    os.makedirs(out, exist_ok=True)
    prev = {(r["week"], r["scope"], r["basis"], r["measure"], r["user_id"]): r["value"]
            for r in read_csv(os.path.join(out, "weekly_figures.csv"))}
    for f in figures:
        k = (str(f["week"]), f["scope"], f["basis"], f["measure"], f["user_id"])
        f["restated"] = "yes" if k in prev and prev[k] != str(f["value"]) else ""
    wc_cols = HEADER + ["source_file", "source_line", "clean_date", "day_status", "stale_flag", "duplicate_flag",
                        "left_out_because", "rule", "corrected_user_id", "corrected_week"]
    for r in rows:
        r["stale_flag"] = "stale" if r.get("stale") else ""
    write_csv(os.path.join(out, "working_copy.csv"), wc_cols, rows)
    write_csv(os.path.join(out, "change_log.csv"), ["week", "source_file", "source_line", "column", "original_value",
                                                    "new_value_or_flag", "rule", "evidence", "simulated_run_date", "real_date"], changes)
    write_csv(os.path.join(out, "findings_log.csv"), ["finding_id", "week", "check_id", "source_file", "source_line",
                                                      "value", "description", "confidence"], findings)
    write_csv(os.path.join(out, "weekly_figures.csv"), ["week", "scope", "basis", "measure", "user_id", "numerator",
                                                        "denominator", "value", "script_version", "rulebook_version", "restated"], figures)
    write_csv(os.path.join(out, "awaiting_decision.csv"), ["week", "case", "detail", "default_applied"], awaiting)
    daily, stats = pricer_views(data, users, findings)
    write_csv(os.path.join(out, "pricer_daily_view.csv"), list(daily[0].keys()) if daily else [], daily)
    write_csv(os.path.join(out, "pricer_stats.csv"), list(stats[0].keys()) if stats else [], stats)


def recompute(state):
    users, holidays, evidence, stake, processed = load_state(state)
    rows, data, findings, changes, awaiting, figures = build(state, processed, users, holidays, evidence, stake)
    write_outputs(state, rows, data, findings, changes, awaiting, figures, users)
    return {"weeks": sorted(p["week"] for p in processed), "findings": len(findings), "changes": len(changes),
            "awaiting_decision": len(awaiting), "script_version": SCRIPT_VERSION, "rulebook_version": RULEBOOK_VERSION}


def run(state, path, as_week=None):
    users, holidays, evidence, stake, processed = load_state(state)
    try:
        week = gate(path, users, processed, state, as_week)
    except GateStop as g:
        return {"status": "stopped at the gate", "reason": g.reason, "detail": g.detail}
    os.makedirs(os.path.join(state, "originals"), exist_ok=True)
    fname = os.path.basename(path)
    dest = os.path.join(state, "originals", fname)
    if os.path.abspath(path) != os.path.abspath(dest):
        shutil.copyfile(path, dest)
    processed = [p for p in processed if p["week"] != week] + [{"week": week, "file": fname}]
    json.dump(processed, open(os.path.join(state, "processed.json"), "w"))
    res = recompute(state)
    res.update({"status": "done", "week": week, "simulated_run_date": iso(simulated_run_date(week))})
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("run")
    a.add_argument("--state", required=True)
    a.add_argument("--file", required=True)
    a.add_argument("--as-week", type=int)
    b = sub.add_parser("recompute")
    b.add_argument("--state", required=True)
    args = ap.parse_args()
    result = run(args.state, args.file, args.as_week) if args.cmd == "run" else recompute(args.state)
    print(json.dumps(result, indent=2, default=str))
    sys.exit(0 if result.get("status", "done") == "done" else 2)
