#!/usr/bin/env python3
"""publish_prep.py: turn quick_out files into ready-to-send payloads.

Usage:
  python3 publish_prep.py --out STATE/quick_out --list chase_list_export.csv

Writes into STATE/quick_out/publish/:
  sheets.json         one entry per tab: range to clear, range to write, values
  chase_changes.json  Chase List rows to update (changed only) and to add
  gmail_draft.json    subject and body for the Henrik note
It changes nothing anywhere. It only writes these three files.
"""
import argparse, csv, html, json, os, re

KEEP_STATUSES = {"Chased, waiting", "Resolved"}       # never changed
UPDATABLE_STATUSES = {"To chase", "Not seen this week"}
REPORTED = "Reported done, to confirm"

TABS = {  # tab: (csv file, last column)
    "health": ("health.csv", "D"),
    "adjustments": ("adjustments.csv", "F"),
    "pricers": ("pricers.csv", "F"),
    "wins": ("wins.csv", "F"),
}
WF_COLS = ["week", "scope", "basis", "measure", "user_id", "numerator",
           "denominator", "value", "script_version", "rulebook_version", "restated"]


def num(v):
    """Numbers as numbers, everything else unchanged."""
    if v == "":
        return ""
    try:
        f = float(v)
    except ValueError:
        return v
    return int(f) if f.is_integer() else f


def read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def sheets(out):
    result = {}
    for tab, (name, last) in TABS.items():
        rows = read(os.path.join(out, name))[1:]          # skip headings
        values = [[num(c) for c in r] for r in rows]
        result[tab] = {"clear": f"{tab}!A2:{last}1000",
                       "write": f"{tab}!A2:{last}{len(values) + 1}",
                       "rows": len(values), "values": values}
    with open(os.path.join(out, "weekly_figures.csv"), newline="", encoding="utf-8") as f:
        wf = [r for r in csv.DictReader(f)
              if r["basis"] == "rule-adjusted" and r["user_id"] == ""]
    values = [[num(r[c]) for c in WF_COLS] for r in wf]
    result["weekly_figures"] = {"clear": "weekly_figures!A2:K1000",   # never column L
                                "write": f"weekly_figures!A2:K{len(values) + 1}",
                                "rows": len(values), "values": values}
    return result


def clean(s):
    """Undo Slack's export escaping so equal text compares equal."""
    s = html.unescape(s or "")
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~])", r"\1", s)
    return s.strip()


def as_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def chase(out, list_csv):
    with open(os.path.join(out, "chase_list.csv"), newline="", encoding="utf-8") as f:
        new = list(csv.DictReader(f))
    current = {}
    if list_csv:
        with open(list_csv, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("Ref"):
                    current[clean(r["Ref"])] = r
    updates, adds, unchanged, protected = [], [], [], []
    for row in new:
        reported = row["status"] == REPORTED
        status = "To chase" if reported else row["status"]
        have = current.get(row["key"])
        if have is None:
            cols = {"Item": row["item"], "Who to chase": row["who_to_chase"],
                    "Why": row["why"], "Due": row["due"], "Source": row["source"],
                    "Week first seen": as_int(row["week_first_seen"]),
                    "Week last seen": as_int(row["week_last_seen"]),
                    "Status": status, "Ref": row["key"]}
            if reported:
                cols[REPORTED] = True
            adds.append(cols)
            continue
        changes = {}
        for col, val in (("Item", row["item"]), ("Due", row["due"]), ("Why", row["why"])):
            if clean(have.get(col)) != clean(val):
                changes[col] = val
        if as_int(have.get("Week last seen")) != as_int(row["week_last_seen"]):
            changes["Week last seen"] = as_int(row["week_last_seen"])
        cur_status = clean(have.get("Status"))
        if cur_status in KEEP_STATUSES:
            protected.append(row["key"])
        elif cur_status in UPDATABLE_STATUSES or cur_status == "":
            if cur_status != status:
                changes["Status"] = status
            ticked = clean(have.get(REPORTED)).lower() in ("true", "yes", "1", "x", "✓")
            if reported and not ticked:
                changes[REPORTED] = True
        if changes:
            updates.append({"record_id": have.get("Record ID"), "ref": row["key"],
                            "columns": changes})
        else:
            unchanged.append(row["key"])
    return {"updates": updates, "adds": adds, "unchanged": unchanged,
            "status_left_alone": protected,
            "list_rows_not_in_csv": sorted(set(current) - {r["key"] for r in new})}


def gmail(out):
    lines = open(os.path.join(out, "note_for_henrik.md"), encoding="utf-8").read().split("\n")
    subject = next(l for l in lines if l.startswith("Subject:"))[len("Subject:"):].strip()
    to_at = next(i for i, l in enumerate(lines) if l.startswith("To:"))
    return {"subject": subject, "to": "", "body": "\n".join(lines[to_at + 1:]).strip("\n")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="STATE/quick_out")
    ap.add_argument("--list", required=True,
                    help="Chase List exported as CSV (slack_read_list format=csv). "
                         "Required: without it every item would look new and be added twice")
    a = ap.parse_args()
    dest = os.path.join(a.out, "publish")
    os.makedirs(dest, exist_ok=True)
    parts = {"sheets.json": sheets(a.out),
             "chase_changes.json": chase(a.out, a.list),
             "gmail_draft.json": gmail(a.out)}
    for name, data in parts.items():
        with open(os.path.join(dest, name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    c = parts["chase_changes.json"]
    print(json.dumps({
        "sheet_rows": {t: v["rows"] for t, v in parts["sheets.json"].items()},
        "chase_updates": len(c["updates"]), "chase_adds": len(c["adds"]),
        "chase_unchanged": len(c["unchanged"]),
        "status_left_alone": c["status_left_alone"],
        "list_rows_not_in_csv": c["list_rows_not_in_csv"],
    }, indent=1))


if __name__ == "__main__":
    main()
