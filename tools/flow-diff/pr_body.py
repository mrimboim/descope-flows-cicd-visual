#!/usr/bin/env python3
"""Build the "what changed" section of a promotion PR from flow_diff.py output folders.
usage: pr_body.py <outRoot> <imageBaseUrl> [--used FILE] [--budget CHARS]

One idea per level, most important first:
  1. a table: one line per flow
  2. per flow: a Before / After table, one row per thing a person changed
  3. pictures as evidence: where in the flow, then each changed area, then screens that look different
Everything a reviewer may skip is in a dropdown. A flow that changed too much to draw says so."""
import json, os, re, sys, html
root, base = sys.argv[1], sys.argv[2].rstrip("/")
opt = lambda k, d: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d
BUDGET, FIRST = int(opt("--budget", 60000)), 25
used = []
ZW = "​"
def t(s, n=400):
    """Text from a flow, made safe: no HTML, no markdown, no #123 / @name links, no broken tables."""
    s = str(s); s = s if len(s) <= n else s[:n - 1] + "…"
    s = html.escape(s, quote=False)
    s = re.sub(r"([\\`*_\[\]|~])", r"\\\1", s)
    s = s.replace("://", ":" + ZW + "//").replace("www.", "www" + ZW + ".")     # show addresses, never turn them into links
    return s.replace("#", "#" + ZW).replace("@", "@" + ZW).replace("\n", "<br>")
def img(flow, f, w=None): used.append(f"{flow}/{f}"); return f'<img src="{base}/{flow}/{f}"' + (f' width="{w}"' if w else "") + ">"
def n(k, word, plural=None): return f"{k} {word if k == 1 else plural or word + 's'}"
def headline(m):
    if m["status"] == "new": return f'**New flow** · {n(m["steps"], "step")} · {n(m.get("screens_total", 0), "screen")}'
    if m["status"] == "deleted": return f'**Flow deleted** · it had {n(m["steps"], "step")}'
    if m["status"] == "unchanged": return "no functional changes (only ids or formatting differ)"
    if m["status"] == "layout": return f'no functional changes ({n(m["moved"], "step")} moved on the canvas)'
    c = m["counts"]; bits = [f'{c["added"]} added' * bool(c["added"]), f'{c["removed"]} removed' * bool(c["removed"]), f'{c["changed"]} changed' * bool(c["changed"])]
    steps = ", ".join(b for b in bits if b)
    out = ([f"steps: {steps}"] if steps else []) + ([n(c["connections"], "connection") + " changed"] if c["connections"] else []) + \
          ([n(c["screens"], "screen") + " changed"] if c["screens"] else []) + ([n(c.get("screens_new", 0), "new screen")] if c.get("screens_new") else []) + \
          ([n(c.get("screens_removed", 0), "screen") + " removed"] if c.get("screens_removed") else []) + ([n(len(m["renamed"]), "step") + " renamed"] if m["renamed"] else [])
    return " · ".join(out) or "small changes"
def table(rows):
    o = ["| Change | Where | Before | After |", "|---|---|---|---|"]
    for r in rows:
        kind = r["kind"] + ("<br><sub>not visible on screen</sub>" if r.get("visible") is False else "")
        o.append(f'| {kind} | {t(r["where"], 160)} | {t(r["before"], 260) or "—"} | {t(r["after"], 260) or "—"} |')
    return o
flows = []
for d in sorted(os.listdir(root)):
    p = os.path.join(root, d, "changes.json")
    if os.path.isfile(p): flows.append(json.load(open(p)))
changed = [m for m in flows if m["status"] not in ("unchanged", "layout")]
quiet = [m for m in flows if m["status"] in ("unchanged", "layout")]
body = ["### What changed", "", "| Flow | What changed |", "|---|---|"]
body += [f'| `{m["flowId"]}` | {headline(m)} |' for m in changed]
body += [f'| `{m["flowId"]}` | {headline(m)} |' for m in quiet]
body.append("")
sections = []
for idx, m in enumerate(changed):
    f = m["flowId"]; text, pics = [], []
    for w in m.get("warnings", []): text += [f"> ⚠️ {t(w)}", ""]
    if m["status"] in ("new", "deleted"):
        names = m.get("step_names", [])
        text += [f'<details><summary>Its {n(len(names), "step")}</summary>', "", ", ".join(t(x, 60) for x in names), "", "</details>", ""]
        if m.get("map"): pics += [img(f, m["map"]), ""]
    else:
        rows = m["rows"]
        if m["too_big"]:
            text += [f"> **Very large change: {len(rows)} changes in {m['areas']} areas.** Every change is listed below. For the full picture, open the flow in the Descope console.", ""]
        if rows: text += table(rows[:FIRST]) + [""]
        rest = rows[FIRST:FIRST + 150]
        if len(rows) > FIRST + 150: text += [f"<sub>{len(rows) - FIRST - 150} further changes are not listed.</sub>", ""]
        if rest: text += [f"<details><summary>{n(len(rest), 'more change')}</summary>", ""] + table(rest) + ["", "</details>", ""]
        if m["renamed"]:
            text += [f'<details><summary>{n(len(m["renamed"]), "step")} renamed</summary>', ""] + [f"- {t(a, 90)} → **{t(b, 90)}**" for a, b in m["renamed"]] + ["", "</details>", ""]
        if m["moved"]: text += [f'<sub>{n(m["moved"], "step")} also moved on the canvas. That has no effect.</sub>', ""]
        if m.get("map"): pics += [img(f, m["map"]), ""]
        R = m["regions"]
        if m["too_big"]: pics += [f"<sub>No zoomed-in diagrams: this flow changed in {m['areas']} areas, which is too many to draw one by one.</sub>", ""]
        if m.get("many"):   # a big change: keep the page short, one dropdown holds them all
            pics += [f"<details><summary><b>Many changes: {len(R)} changed areas.</b> Show the zoomed-in diagrams (numbers match the map)</summary>", "", "<blockquote>", ""]
        for i, r in enumerate(R):
            pics += [f"<details{' open' if len(R) <= 2 and r.get('structural', True) else ''}><summary>Diagram {i + 1} of {len(R)} · {html.escape(r['title'])}</summary>", "", img(f, r["file"]), "", "</details>"]
        if m.get("many"): pics += ["", "</blockquote>", "", "</details>"]
        if R: pics.append("")
    shots = [s for s in m["screens"] if s["image"]]
    for s in m["screens"]:
        if not (s["image"] or s["tree"]): continue
        label = {"added": "New screen", "new": "Screen", "removed": "Removed screen", "deleted": "Screen"}.get(s["status"], "Screen")
        pics += [f"<details{' open' if s['image'] and len(shots) <= 2 else ''}><summary>{label}: {html.escape(s['name'][:80])}" +
                 ("" if s["image"] else " · looks the same, see the table") + "</summary>", ""]
        if s["image"]: pics += [img(f, s["image"], 860 if s["status"] == "modified" else 430), ""]
        if s["tree"]: pics += ["<details><summary>Structure of this screen</summary>", "", img(f, s["tree"]), "", "</details>", ""]
        pics += ["</details>"]
    hidden = len(m["screens"]) - sum(1 for s in m["screens"] if s["image"] or s["tree"])
    if m.get("screens_skipped"): pics += ["", f'<sub>Showing {len(m["screens"])} of {m["screens_total"]} screens. Not shown: ' + ", ".join(t(x, 50) for x in m["screens_skipped"]) + ".</sub>"]
    sections.append((m, text, pics))
size = len("\n".join(body)) + sum(len("\n".join(tx)) + 200 for _, tx, _ in sections)
for idx, (m, text, pics) in enumerate(sections):
    cost = len("\n".join(pics)); keep = size + cost <= BUDGET
    if keep: size += cost
    else:
        for u in [u for u in used if any(u in x for x in pics)]: used.remove(u)
        pics = ["<sub>Pictures for this flow were left out: the PR description would be too long for GitHub.</sub>"] if pics else []
    op = " open" if len(sections) <= 3 or idx == 0 else ""
    body += [f"<details{op}>", f'<summary><b>{html.escape(m["flowId"])}</b> · {re.sub(r"[*]", "", headline(m))}</summary>', ""] + text + pics + ["", "</details>", ""]
print("\n".join(body))
if "--used" in sys.argv: open(opt("--used", ""), "w").write("\n".join(dict.fromkeys(used)) + "\n")
