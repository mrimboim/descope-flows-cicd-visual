#!/usr/bin/env python3
"""Compare two versions of a Descope flow and describe the change for a reviewer.

usage: flow_diff.py <old> <new> -o <outDir> [--theme theme.json] [--names names.json] [--no-screens]

<old> / <new> are a flow file as GET /v1/mgmt/flow returns it (flows/<env>/<id>.json) or a
snapshot folder. "-" or a path that does not exist means "no flow" (a new or deleted flow).

Writes into <outDir>:
  changes.json      what a reviewer needs: one row per thing a person changed (kind, where,
                    before, after), renamed steps, and which pictures were produced
  00-map.svg        the whole flow with the changed steps coloured (2+ changed areas)
  10-region-NN.svg  one zoomed-in diagram per changed area, in the console's layout
  20-screen-NN.svg  structure of a changed screen with the changes listed
  21-screen-*.png   before / after render of a screen, only when it looks different
                    (needs node, the packages in package.json and Chrome; see screens.js)
  diff.json         the raw diff

Export noise is ignored: a setting that is missing, null, "", false or empty means the same
thing; surrounding whitespace never counts; fields the console derives are skipped.
Python 3 standard library only.
"""
import json, sys, os, re, argparse, html, math
from collections import defaultdict

# ---------------------------------------------------------------- constants
DERIVED_FIELDS = {"inputsMetadata", "allInputKeys", "inputKeys",
                  "calculatedInputKeys", "contextKeys",
                  # copies of the screen kept on the screen task by older exports; the
                  # screen itself is diffed separately, so these never mean "step modified"
                  "htmlTemplate", "interactions", "clientScripts", "componentsConditions",
                  "componentsConnectors", "connectorComponentProps", "dynamicSelects",
                  "recoveryCodesData"}
NOISE_PROP_NAMES = {"tooltipText"}          # known version-bump default props
NOISE_MIN_REPEAT = 3                        # same prop:value added to >=N nodes => noise
END_ACTIONS = {"logged-in"}

C = {  # colors
    "added":     "#1a7f37",
    "removed":   "#cf222e",
    "modified":  "#bf8700",
    "moved":     "#8250df",   # purple: moved = dotted lines + purple block; modified = orange block
    "unchanged": "#d0d7de",
    "text":      "#1f2328",
    "dim":       "#656d76",
    "bg":        "#ffffff",
    "card":      "#ffffff",
    "border":    "#d0d7de",
}
# console block palette: screens dark blue, actions purple, subflows pink,
# conditions green, connectors orange
TYPE_COLOR = {"screen": "#1f5c99", "condition": "#0e9f6e", "automated": "#8b5cf6",
              "connector": "#f59e0b", "flow": "#ec4899", "end": "#1f2328",
              "start": "#1f2328"}
TYPE_ICON = {"screen": "▢", "condition": "⑂", "automated": "⚡",
             "connector": "⬡", "flow": "⧉", "end": "◉", "start": "▶"}
CONNECTOR_ACTIONS = {"connector", "email-connector", "sms-connector",
                     "voice-connector", "im-connector"}

def esc(s): return html.escape(str(s), quote=True)
def tw(s, fs=12): return len(str(s)) * fs * 0.60   # crude text width estimate

# ---------------------------------------------------------------- load & normalize
EMPTY_FLOW = {"flowId": "", "metadata": {}, "contents": {"tasks": {}}, "screens": [], "references": {}}

def load_flow(path):
    if not path or path == "-" or not os.path.exists(path):
        return json.loads(json.dumps(EMPTY_FLOW))
    return _load_flow(path)

def _load_flow(path):
    """Accepts either a console export (single JSON file with contents/screens/
    metadata) or a descope CLI snapshot flow DIRECTORY (contents.json +
    metadata.json + screen-*.json files)."""
    if os.path.isdir(path):
        def rd(p):
            with open(p) as f:
                return json.load(f)
        flow = {"flowId": os.path.basename(os.path.normpath(path))}
        cpath, mpath = os.path.join(path, "contents.json"), os.path.join(path, "metadata.json")
        flow["contents"] = rd(cpath) if os.path.exists(cpath) else {"tasks": {}}
        flow["metadata"] = rd(mpath) if os.path.exists(mpath) else {}
        flow["screens"] = [rd(os.path.join(path, f)) for f in sorted(os.listdir(path))
                           if f.startswith("screen-") and f.endswith(".json")]
        return flow
    with open(path) as f:
        data = json.load(f)
    if "contents" not in data and "flow" in data:  # tolerate {"flow": {...}} wrappers
        return data["flow"]
    return data

def node_kind(task):
    action = task.get("action") or ""
    if action in END_ACTIONS: return "end"
    if (action in CONNECTOR_ACTIONS or "connector" in action
            or action.startswith("recaptcha")
            or task.get("connectorId") or task.get("connectorTemplate")):
        return "connector"
    return task.get("type") or "automated"

def normalize(flow):
    """Merge <id>.end grouped tasks, build node/edge model like the console does."""
    raw = dict(flow["contents"]["tasks"])
    tasks, remap = {}, {}
    for tid in raw:
        if tid.endswith(".end") and tid[:-4] in raw:
            remap[tid] = tid[:-4]
    for tid, t in raw.items():
        if tid in remap:
            continue
        tasks[tid] = dict(t)
    # merge grouped ends: absorb rules + errorHandlingV2 into base
    for endid, base in remap.items():
        et = raw[endid]
        b = tasks[base]
        rules = list((b.get("next") or {}).get("rules") or [])
        for r in (et.get("next") or {}).get("rules") or []:
            rules.append(dict(r))
        b["next"] = {"rules": rules}
        eh = dict(b.get("errorHandlingV2") or {})
        for k, v in (et.get("errorHandlingV2") or {}).items():
            eh.setdefault(k, v)
        if eh: b["errorHandlingV2"] = eh
    # edges: (src, interactionId, dst) with remapped/grouped ids, drop internal pair edges
    edges = []
    for tid, t in tasks.items():
        for r in (t.get("next") or {}).get("rules") or []:
            dst = remap.get(r.get("taskId"), r.get("taskId"))
            if dst == tid:
                continue  # internal send->verify edge of a grouped pair
            edges.append((tid, r.get("interactionId") or "", dst))
    screens = {s["screenId"]: s.get("contents") or {} for s in flow.get("screens") or []}
    # per-screen interactions registry (authoritative id -> label/type/icon)
    screen_interactions = {s["screenId"]: {i.get("id"): i for i in s.get("interactions") or []}
                           for s in flow.get("screens") or []}
    meta = flow.get("metadata") or {}
    return {"tasks": tasks, "edges": edges, "screens": screens,
            "screen_interactions": screen_interactions, "meta": meta,
            "flowId": flow.get("flowId", "flow"), "startTask": flow["contents"].get("startTask")}

# ---------------------------------------------------------------- diff engine
def _empty(v): return v is None or v is False or v == "" or v == [] or v == {}

def deep_norm(v):
    """Export-noise normalizer. A setting that is missing, null, "", false, [] or {}
    means the same thing ("not set"), and so does an argument wrapper with a type but
    no value. Surrounding whitespace in text never counts as a change."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            x = deep_norm(x)
            if not _empty(x): out[k] = x
        return {} if set(out) == {"type"} and isinstance(out["type"], str) and "value" in v else out
    if isinstance(v, list):
        return [deep_norm(x) for x in v]
    if isinstance(v, str):
        return v.strip()
    return v

def leaf_changes(a, b, prefix=""):
    """Recursive value-level diff: returns [[path, old, new], ...] of changed leaves."""
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            p = f"{prefix}.{k}" if prefix else str(k)
            if k not in a: out.append([p, None, b[k]])
            elif k not in b: out.append([p, a[k], None])
            elif a[k] != b[k]: out.extend(leaf_changes(a[k], b[k], p))
    elif isinstance(a, list) and isinstance(b, list):
        out.append([prefix, a, b])  # lists shown whole (order matters)
    elif a != b:
        out.append([prefix, a, b])
    return out

def strip_for_compare(t):
    # 'view' = position (tracked separately as "moved");
    # 'next' = connections (tracked separately as edge add/remove/rewire) —
    # neither counts as an intrinsic modification of the block itself.
    return deep_norm({k: v for k, v in t.items()
                      if k not in DERIVED_FIELDS and k not in ("view", "next")})

def diff_tasks(o, n):
    """'modified' and 'moved' are independent — a task can be both."""
    out = {"added": [], "removed": [], "modified": {}, "moved": [], "derived_only": []}
    ok, nk = set(o), set(n)
    out["added"] = sorted(nk - ok)
    out["removed"] = sorted(ok - nk)
    for tid in sorted(ok & nk):
        a, b = strip_for_compare(o[tid]), strip_for_compare(n[tid])
        if a != b:
            fields = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
            out["modified"][tid] = fields
        if o[tid].get("view") != n[tid].get("view"):
            out["moved"].append(tid)
        if a == b and o[tid].get("view") == n[tid].get("view") and \
           {k: v for k, v in o[tid].items() if k not in ("view",)} != \
           {k: v for k, v in n[tid].items() if k not in ("view",)}:
            out["derived_only"].append(tid)
    return out

def diff_edges(oe, ne):
    os_, ns_ = set(oe), set(ne)
    added, removed = ns_ - os_, os_ - ns_
    rewired = []
    for (s, i, d) in sorted(added):
        for (s2, i2, d2) in sorted(removed):
            if s == s2 and i == i2 and d != d2:
                rewired.append({"src": s, "interactionId": i, "old": d2, "new": d})
                added.discard((s, i, d)); removed.discard((s2, i2, d2))
                break
    return {"added": sorted(added), "removed": sorted(removed), "rewired": rewired}

def diff_screens(o, n, noise_filter=True):
    """Craft-node level diff with version-bump noise suppression."""
    # pass 1: count identical prop additions across all common screens
    addition_counts = defaultdict(int)
    common = set(o) & set(n)
    for sid in common:
        for nid in set(o[sid]) & set(n[sid]):
            po = (o[sid][nid].get("props") or {})
            pn = (n[sid][nid].get("props") or {})
            for k in set(pn) - set(po):
                addition_counts[(k, json.dumps(pn[k], sort_keys=True))] += 1

    def is_noise(prop, oldv, newv):
        if not noise_filter: return False
        if prop in NOISE_PROP_NAMES: return True
        if oldv is _MISSING and addition_counts[(prop, json.dumps(newv, sort_keys=True))] >= NOISE_MIN_REPEAT:
            return True
        return False

    _MISSING = object()
    result = {"added": sorted(set(n) - set(o)), "removed": sorted(set(o) - set(n)),
              "modified": {}, "noise_suppressed": 0}
    for sid in sorted(common):
        co, cn = o[sid], n[sid]
        nodes_added = sorted(set(cn) - set(co))
        nodes_removed = sorted(set(co) - set(cn))
        prop_changes = {}  # nodeId -> [(prop, old, new)]
        for nid in sorted(set(co) & set(cn)):
            if co[nid] == cn[nid]:
                continue
            po, pn = co[nid].get("props") or {}, cn[nid].get("props") or {}
            changes = []
            for k in sorted(set(po) | set(pn)):
                a = po.get(k, _MISSING); b = pn.get(k, _MISSING)
                if a is _MISSING and b is _MISSING: continue
                if a == b: continue
                if isinstance(a, str) and isinstance(b, str) and a.strip() == b.strip(): continue
                if _empty(None if a is _MISSING else a) and _empty(None if b is _MISSING else b): continue
                if k == "aria-label" and a is _MISSING and isinstance(b, str) and \
                   b.strip() == str(pn.get("children", "")).strip(): continue   # auto-filled from the text
                if is_noise(k, a, b):
                    result["noise_suppressed"] += 1
                    continue
                changes.append((k, None if a is _MISSING else a,
                                   None if b is _MISSING else b))
            # non-prop structural changes (parent / nodes order / type)
            for k in ("parent", "nodes", "type", "hidden", "displayName"):
                if co[nid].get(k) != cn[nid].get(k):
                    if k == "nodes":   # children added/removed are reported on their own; only a re-order counts here
                        ka = [x for x in co[nid].get(k) or [] if x in cn]; kb = [x for x in cn[nid].get(k) or [] if x in co]
                        if ka == kb: continue
                    changes.append((f"<{k}>", co[nid].get(k), cn[nid].get(k)))
            if changes:
                prop_changes[nid] = changes
        if nodes_added or nodes_removed or prop_changes:
            result["modified"][sid] = {"nodes_added": nodes_added,
                                       "nodes_removed": nodes_removed,
                                       "prop_changes": prop_changes}
    return result

def atomic_str(a):
    t = (a.get("target") or {}).get("value", "?")
    op = a.get("operator", "?")
    p = (a.get("predicate") or {}).get("value", "")
    s = f"{t} {op}"
    if p not in ("", None): s += f" {p}"
    return s

def cond_map(task):
    return {c.get("interactionId"): c for c in task.get("conditions") or []}

def diff_conditions(o, n):
    out = {}
    for tid in set(o) & set(n):
        if o[tid].get("type") != "condition" and n[tid].get("type") != "condition":
            continue
        co, cn = cond_map(o[tid]), cond_map(n[tid])
        entries = []
        for iid in sorted(set(co) | set(cn)):
            a, b = co.get(iid), cn.get(iid)
            if deep_norm(a) == deep_norm(b): continue
            if a is None:
                entries.append({"branch": b.get("name", iid), "status": "added",
                                "new": [atomic_str(x) for x in b.get("atomicConditions") or []]})
            elif b is None:
                entries.append({"branch": a.get("name", iid), "status": "removed",
                                "old": [atomic_str(x) for x in a.get("atomicConditions") or []]})
            else:
                entries.append({"branch": b.get("name", iid), "status": "modified",
                                "old": [atomic_str(x) for x in a.get("atomicConditions") or []],
                                "new": [atomic_str(x) for x in b.get("atomicConditions") or []],
                                "renamed_from": a.get("name") if a.get("name") != b.get("name") else None})
        if entries:
            out[tid] = entries
    # condition tasks added/removed entirely are covered by task diff; include their branches
    return out

def diff_errors(o, n):
    rows = []
    for tid in sorted(set(o) | set(n)):
        eo = deep_norm((o.get(tid) or {}).get("errorHandlingV2") or {})
        en = deep_norm((n.get(tid) or {}).get("errorHandlingV2") or {})
        if eo == en: continue
        name = (n.get(tid) or o.get(tid) or {}).get("name", tid)
        for etype in sorted(set(eo) | set(en)):
            a, b = eo.get(etype), en.get(etype)
            if a == b: continue
            rows.append({"task": tid, "taskName": name, "error": etype,
                         "old": a, "new": b,
                         "status": "added" if a is None else "removed" if b is None else "modified"})
    return rows

def build_diff(old, new, noise_filter=True):
    td = diff_tasks(old["tasks"], new["tasks"])
    ed = diff_edges(old["edges"], new["edges"])
    sd = diff_screens(old["screens"], new["screens"], noise_filter)
    cd = diff_conditions(old["tasks"], new["tasks"])
    erd = diff_errors(old["tasks"], new["tasks"])
    # a screen task whose screen CONTENTS changed is a modified block
    for tid, t in new["tasks"].items():
        if tid in td["added"]:
            continue
        if t.get("screenId") in sd["modified"]:
            td["modified"].setdefault(tid, []).append("screen")
    # value-level diff per modified task ("what actually changed inside the field")
    td["field_changes"] = {}
    for tid in td["modified"]:
        if tid not in old["tasks"] or tid not in new["tasks"]:
            continue
        a = strip_for_compare(old["tasks"][tid]); b = strip_for_compare(new["tasks"][tid])
        # conditions & errorHandlingV2 get their own dedicated diff/panels
        for skip in ("conditions", "errorHandlingV2"):
            a.pop(skip, None); b.pop(skip, None)
        ch = leaf_changes(a, b)
        if ch:
            td["field_changes"][tid] = ch
    return {"flowId": new["flowId"],
            "componentsVersion": {"old": old["meta"].get("componentsVersion"),
                                  "new": new["meta"].get("componentsVersion")},
            "tasks": td, "edges": ed, "screens": sd, "conditions": cd, "errors": erd}

# ---------------------------------------------------------------- graph model for rendering
def interaction_label(flow, task, iid):
    if not iid: return ""
    if task.get("type") == "condition":
        for c in task.get("conditions") or []:
            if c.get("interactionId") == iid:
                return c.get("name", iid)
    sid = task.get("screenId")
    if sid and sid in flow["screens"]:
        node = flow["screens"][sid].get(iid)
        if node:
            p = node.get("props") or {}
            ch = p.get("children") or p.get("label")
            if isinstance(ch, str) and ch.strip():
                return ch.strip()
    # LAST-RESORT fallback, only when the label would otherwise be a raw
    # component id (e.g. passkey autofill registered on an email/phone input
    # whose label prop is empty): use the screen's interactions registry and
    # the component's displayName, e.g. "Email Input · passkey".
    rec = (flow.get("screen_interactions") or {}).get(sid or "", {}).get(iid)
    if rec:
        if isinstance(rec.get("label"), str) and rec["label"].strip():
            return rec["label"].strip()
        node = flow["screens"].get(sid, {}).get(iid) if sid else None
        disp = (node or {}).get("displayName") or rec.get("type") or ""
        icon = rec.get("icon") or ""
        friendly = " · ".join(x for x in (disp, icon) if x)
        if friendly:
            return friendly
    return iid

def build_render_model(old, new, diff):
    """Nodes/edges union of both files, each tagged with a diff status."""
    tasks_o, tasks_n = old["tasks"], new["tasks"]
    all_ids = sorted(set(tasks_o) | set(tasks_n))
    td = diff["tasks"]
    node_status, node_moved = {}, set(td["moved"])
    for tid in all_ids:
        if tid in td["added"]: node_status[tid] = "added"
        elif tid in td["removed"]: node_status[tid] = "removed"
        elif tid in td["modified"]: node_status[tid] = "modified"
        else: node_status[tid] = "unchanged"

    # edges with status; rewired => two edges (old faded, new highlighted)
    edges = []
    added = set(map(tuple, diff["edges"]["added"]))
    removed = set(map(tuple, diff["edges"]["removed"]))
    rew_new = {(r["src"], r["interactionId"], r["new"]) for r in diff["edges"]["rewired"]}
    rew_old = {(r["src"], r["interactionId"], r["old"]) for r in diff["edges"]["rewired"]}
    for e in sorted(set(new["edges"]) | set(old["edges"])):
        if e in rew_new: st = "rewired-new"
        elif e in rew_old: st = "rewired-old"
        elif e in added: st = "added"
        elif e in removed: st = "removed"
        elif e[0] in node_moved or e[2] in node_moved:
            st = "moved"   # a moved block shows on its connecting lines, not the block
        else: st = "unchanged"
        edges.append({"src": e[0], "iid": e[1], "dst": e[2], "status": st})

    nodes = {}
    for tid in all_ids:
        t = tasks_n.get(tid) or tasks_o.get(tid)
        src_flow = new if tid in tasks_n else old
        view = t.get("view") or {}
        # interaction rows = ordered unique iids used by this node's edges
        iids, seen = [], set()
        for e in edges:
            if e["src"] == tid and e["iid"] not in seen:
                seen.add(e["iid"]); iids.append((e["iid"], e["status"]))
        def lbl(iid):
            # resolve from new first, then old (removed interactions only exist in old)
            for fl, tm in ((new, tasks_n), (old, tasks_o)):
                if tid in tm:
                    v = interaction_label(fl, tm[tid], iid)
                    if v != iid:
                        return v
            return iid
        rows = [{"iid": iid,
                 "label": lbl(iid),
                 "status": ("added" if st in ("added", "rewired-new") else
                            "removed" if st == "removed" else "unchanged")}
                for iid, st in iids]
        # dedupe rewired old/new rows (same iid appears once)
        kind = node_kind(t)
        nodes[tid] = {"id": tid, "name": t.get("name", tid), "kind": kind,
                      "x": view.get("x", 0), "y": view.get("y", 0),
                      "rows": rows, "status": node_status[tid],
                      "moved": tid in node_moved,
                      "modified_fields": td["modified"].get(tid, [])}
    return nodes, edges

# ---------------------------------------------------------------- SVG rendering
NODE_W, HEAD_H, ROW_H, PAD = 250, 34, 22, 10

def node_height(n):
    if n["kind"] in ("start", "end"): return 36
    return HEAD_H + max(1, len(n["rows"])) * ROW_H + PAD

def node_box(n):
    return (n["x"], n["y"], NODE_W, node_height(n))

def row_y(n, iid):
    for i, r in enumerate(n["rows"]):
        if r["iid"] == iid:
            return n["y"] + HEAD_H + i * ROW_H + ROW_H / 2
    return n["y"] + node_height(n) / 2

def clip(s, maxw, fs=12):
    s = str(s)
    maxc = max(3, int(maxw / (fs * 0.60)))
    return s if len(s) <= maxc else s[:maxc - 1] + "…"

def svg_node(n):
    x, y, w, h = node_box(n)
    st, kind = n["status"], n["kind"]
    moved_only = n.get("moved") and st == "unchanged"
    if moved_only:
        st = "moved"  # purple block; if also modified, orange (modified) wins
    tc = TYPE_COLOR.get(kind, "#2563eb")
    parts = []
    op = 0.6 if st == "unchanged" else 1.0
    parts.append(f'<g opacity="{op}">')
    if kind in ("start", "end"):
        label = "Start" if kind == "start" else n["name"]
        stroke = C.get(st, C["border"]) if st != "unchanged" else C["border"]
        dash = ' stroke-dasharray="6 4"' if st == "removed" else ""
        parts.append(f'<rect x="{x}" y="{y}" rx="18" width="{w}" height="{h}" fill="#f6f8fa" '
                     f'stroke="{stroke}" stroke-width="{2 if st != "unchanged" else 1.5}"{dash}/>')
        parts.append(f'<text x="{x + w/2}" y="{y + h/2 + 4}" font-size="13" font-weight="600" '
                     f'text-anchor="middle" fill="{C["text"]}">{TYPE_ICON[kind]} {esc(clip(label, w-40, 13))}</text>')
    else:
        stroke = C.get(st, C["border"]) if st != "unchanged" else C["border"]
        sw = 2.5 if st != "unchanged" else 1
        dash = ' stroke-dasharray="7 5"' if st == "removed" else ""
        parts.append(f'<rect x="{x}" y="{y}" rx="10" width="{w}" height="{h}" fill="{C["card"]}" '
                     f'stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        parts.append(f'<path d="M{x} {y+10} q0 -10 10 -10 h{w-20} q10 0 10 10 v{HEAD_H-10} h-{w} z" fill="{tc}" fill-opacity="0.22"/>')
        parts.append(f'<text x="{x+10}" y="{y+22}" font-size="13" font-weight="700" fill="{tc}">'
                     f'{TYPE_ICON.get(kind,"")} {esc(clip(n["name"], w-60, 13))}</text>')
        for i, r in enumerate(n["rows"]):
            ry = y + HEAD_H + i * ROW_H
            rc = C.get(r["status"], C["dim"]) if r["status"] != "unchanged" else C["dim"]
            weight = "600" if r["status"] != "unchanged" else "400"
            parts.append(f'<text x="{x+12}" y="{ry+15}" font-size="11" fill="{rc}" '
                         f'font-weight="{weight}">{esc(clip(r["label"], w-40, 11))}</text>')
            parts.append(f'<circle cx="{x+w}" cy="{ry+ROW_H/2}" r="3.5" fill="{rc}"/>')
    # status badge (moved+modified: block is orange Δ, its lines stay purple dotted)
    if st in ("added", "removed", "modified", "moved"):
        badge = {"added": "+", "removed": "−", "modified": "Δ", "moved": "↔"}[st]
        parts.append(f'<circle cx="{x+w}" cy="{y}" r="11" fill="{C[st]}"/>')
        parts.append(f'<text x="{x+w}" y="{y+4.5}" font-size="13" font-weight="700" '
                     f'text-anchor="middle" fill="#fff">{badge}</text>')
    parts.append("</g>")
    return "".join(parts)

_EXTENT = []   # y extent of routed lines in the panel being drawn (render_graph reads it)

def _hits(x1, y1, x2, y2, nodes, skip=()):
    """Does this horizontal or vertical segment pass through a step box?"""
    lx, hx, ly, hy = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
    for k, n in nodes.items():
        if k in skip: continue
        nx, ny, nw, nh = node_box(n)
        if lx < nx + nw + 8 and hx > nx - 8 and ly < ny + nh + 8 and hy > ny - 8:
            return True
    return False

def _rounded(pts, r=14):
    """Right-angled line through pts with rounded corners."""
    d = f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        def toward(p, q):
            L = math.hypot(q[0] - p[0], q[1] - p[1]) or 1
            k = min(r, L / 2) / L
            return p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k
        p1, p2 = toward(b, a), toward(b, c)
        d += f" L{p1[0]:.1f} {p1[1]:.1f} Q{b[0]:.1f} {b[1]:.1f} {p2[0]:.1f} {p2[1]:.1f}"
    return d + f" L{pts[-1][0]:.1f} {pts[-1][1]:.1f}"

def route_edge(e, src, dst, nodes):
    """Pick a path by where the target sits relative to the source:
       next column  -> the usual smooth curve
       same column  -> a bracket down/up the right-hand side, entering from the right
       behind, or far ahead with a box in the way -> out, along a clear lane above or
       below the boxes, and in from the left. Lines never cross a step box."""
    x1 = src["x"] + NODE_W
    y1 = row_y(src, e["iid"]) if src["kind"] not in ("start", "end") else src["y"] + node_height(src) / 2
    x2, y2 = dst["x"], dst["y"] + node_height(dst) / 2
    skip = (e["src"], e["dst"])
    jitter = (sum(map(ord, e["src"] + str(e["iid"]))) % 4) * 7      # keeps parallel lines apart
    forward = x2 >= x1 + 16
    if e["src"] != e["dst"] and not forward and dst["x"] + NODE_W > src["x"]:
        # target sits above/below the source and overlaps it sideways
        above = dst["y"] + node_height(dst) <= src["y"]
        below = dst["y"] >= src["y"] + node_height(src)
        cx = x1 + 22 + jitter
        if (above or below) and dst["x"] + 24 <= cx <= dst["x"] + NODE_W - 24:
            # it sticks out past our right edge: drop straight onto its top (or bottom) edge
            ey = dst["y"] - 7 if below else dst["y"] + node_height(dst) + 7
            if not _hits(cx, y1, cx, ey, nodes, skip):
                return _rounded([(x1, y1), (cx, y1), (cx, ey)])
        # otherwise a bracket round the right-hand side, entering from the right
        right = max(x1, dst["x"] + NODE_W)
        lane = right + 24 + jitter
        return _rounded([(x1, y1), (lane, y1), (lane, y2), (dst["x"] + NODE_W + 7, y2)])
    if forward:
        dx = max(50, abs(x2 - x1) * 0.45)
        def bez(t):
            a, b, c, d = (x1, y1), (x1 + dx, y1), (x2 - dx, y2), (x2 - 6, y2)
            u = 1 - t
            return (u**3*a[0] + 3*u*u*t*b[0] + 3*u*t*t*c[0] + t**3*d[0],
                    u**3*a[1] + 3*u*u*t*b[1] + 3*u*t*t*c[1] + t**3*d[1])
        pts = [bez(i / 24) for i in range(1, 24)]
        if not any(_hits(px, py, px, py, nodes, skip) for px, py in pts):
            return f"M{x1} {y1} C {x1+dx} {y1}, {x2-dx} {y2}, {x2-6} {y2}"
    out_x, in_x = x1 + 22 + jitter, x2 - 22 - jitter
    lo = max(src["y"] + node_height(src), dst["y"] + node_height(dst)) + 22
    hi = min(src["y"], dst["y"]) - 22
    best = None
    for k in range(60):
        for yl in (lo + 16 * k, hi - 16 * k):
            if (_hits(out_x, yl, in_x, yl, nodes) or _hits(out_x, y1, out_x, yl, nodes, (e["src"],))
                    or _hits(in_x, yl, in_x, y2, nodes, (e["dst"],))):
                continue
            cost = abs(yl - y1) + abs(yl - y2)
            if best is None or cost < best[0]: best = (cost, yl)
        if best: break
    yl = best[1] if best else lo
    _EXTENT.append(yl)
    return _rounded([(x1, y1), (out_x, y1), (out_x, yl), (in_x, yl), (in_x, y2), (x2 - 7, y2)])

def _through_box(path, nodes):
    """Self-check: ids of step boxes a right-angled line runs through (it must touch none)."""
    if " C " in path: return []
    nums = [float(v) for v in re.findall(r"-?[\d.]+", path)]
    pts = list(zip(nums[0::2], nums[1::2])); bad = set()
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        for k, n in nodes.items():
            x, y, w, h = node_box(n)
            if min(ax, bx) < x + w - 3 and max(ax, bx) > x + 3 and min(ay, by) < y + h - 3 and max(ay, by) > y + 3:
                bad.add(k)
    return sorted(bad)

def svg_edge(e, nodes):
    src, dst = nodes.get(e["src"]), nodes.get(e["dst"])
    if not src or not dst: return ""
    path = route_edge(e, src, dst, nodes)
    for k in _through_box(path, nodes):
        print(f'⚠ line {e["src"]}→{e["dst"]} runs through box {k}', file=sys.stderr)
    ex, ey = [float(v) for v in re.findall(r"-?[\d.]+", path)[-2:]]
    bx, by, bw, bh = node_box(dst)
    if not (bx - 9 <= ex <= bx + bw + 9 and by - 9 <= ey <= by + bh + 9):
        print(f'⚠ line {e["src"]}→{e["dst"]} ends {ex:.0f},{ey:.0f}, not at its target box', file=sys.stderr)
    st = e["status"]
    color = {"added": C["added"], "removed": C["removed"], "rewired-new": C["modified"],
             "rewired-old": C["removed"], "moved": C["moved"], "unchanged": "#b1b8c0"}[st]
    width = 1.2 if st == "unchanged" else (1.8 if st == "moved" else 2.2)
    op = 0.75 if st == "unchanged" else (0.6 if st == "rewired-old" else 1.0)
    dash = (' stroke-dasharray="7 5"' if st in ("removed", "rewired-old")
            else ' stroke-dasharray="2 4"' if st == "moved" else "")
    marker = {"added": "arr-added", "removed": "arr-removed", "rewired-new": "arr-modified",
              "rewired-old": "arr-removed", "moved": "arr-moved", "unchanged": "arr-dim"}[st]
    return (f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
            f'opacity="{op}"{dash} marker-end="url(#{marker})"/>')

MARKERS = "".join(
    f'<marker id="arr-{k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
    f'markerHeight="7" orient="auto-start-reverse">'
    f'<path d="M0 0 L10 5 L0 10 z" fill="{c}"/></marker>'
    for k, c in [("added", C["added"]), ("removed", C["removed"]),
                 ("modified", C["modified"]), ("moved", C["moved"]), ("dim", "#b1b8c0")])

LEGEND_MOVED = True

def legend_svg(x, y):
    # solid swatch with the same badge symbol used on the blocks; moved also
    # shows the dotted-line treatment its connections get
    items = [("added", "Added", "+", False), ("removed", "Removed", "−", False),
             ("modified", "Modified", "Δ", False), ("moved", "Moved", "↔", True),
             ("unchanged", "Unchanged", "", False)]
    if not LEGEND_MOVED: items = [i for i in items if i[0] != "moved"]
    parts, cx = [], x
    for key, lbl, sym, dotted_line in items:
        parts.append(f'<rect x="{cx}" y="{y}" width="16" height="16" rx="4" fill="{C[key]}"/>')
        if sym:
            parts.append(f'<text x="{cx+8}" y="{y+12.5}" font-size="12" font-weight="700" '
                         f'text-anchor="middle" fill="#fff">{sym}</text>')
        cx += 21
        if dotted_line:
            parts.append(f'<line x1="{cx}" y1="{y+8}" x2="{cx+18}" y2="{y+8}" stroke="{C[key]}" '
                         f'stroke-width="2.5" stroke-dasharray="2 4"/>')
            cx += 22
        parts.append(f'<text x="{cx}" y="{y+12.5}" font-size="12" fill="{C["text"]}">{lbl}</text>')
        cx += tw(lbl, 12) + 26
    return "".join(parts)

MAX_COLS = 4       # widest a region panel may get, in columns of steps

def compact_nodes(ns):
    """Close up empty canvas between the nodes of a panel. Keeps every left-of / above
    relationship from the console layout; only gaps wider than one node are shortened."""
    out = {k: dict(v) for k, v in ns.items()}
    def squeeze(axis, cap):
        vals = sorted({n[axis] for n in out.values()})
        pos, m = 0, {}
        for i, v in enumerate(vals):
            if i: pos += min(v - vals[i - 1], cap)
            m[v] = pos
        for n in out.values(): n[axis] = m[n[axis]]
    squeeze("x", NODE_W + 110)
    squeeze("y", max(node_height(n) for n in out.values()) + 36)
    if max(n["x"] for n in out.values()) > (MAX_COLS - 1) * (NODE_W + 110):
        # still too wide to read in a PR: fold into MAX_COLS columns, keeping the
        # console's left-to-right order across columns and top-to-bottom order within one
        xs = sorted({n["x"] for n in out.values()})
        col = {x: min(MAX_COLS - 1, i * MAX_COLS // len(xs)) for i, x in enumerate(xs)}
        stacks = defaultdict(list)
        for n in out.values(): stacks[col[n["x"]]].append(n)
        for c, stack in stacks.items():
            y = 0
            for n in sorted(stack, key=lambda n: (n["y"], n["x"])):
                n["x"], n["y"] = c * (NODE_W + 150), y
                y += node_height(n) + 34
    return out

def render_graph(nodes, edges, title, subtitle="", only_ids=None, compact=False, notes=()):
    ns = {k: v for k, v in nodes.items() if not only_ids or k in only_ids}
    es = [e for e in edges if (not only_ids) or (e["src"] in only_ids and e["dst"] in only_ids)]
    if not ns: return None
    if compact:
        ns = compact_nodes(ns)
        for n in ns.values(): n["moved"] = False          # position changes mean nothing here
        es = [dict(e, status="unchanged") if e["status"] == "moved" else e for e in es]
    del _EXTENT[:]
    edge_svgs = [svg_edge(e, ns) for e in sorted(es, key=lambda e: e["status"] != "unchanged")]
    xs = [v["x"] for v in ns.values()]; ys = [v["y"] for v in ns.values()]
    minx, miny = min(xs) - 60, min(ys + _EXTENT) - 100
    maxx = max(v["x"] + NODE_W for v in ns.values()) + 60
    maxy = max([v["y"] + node_height(v) for v in ns.values()] + _EXTENT) + 40 + 18 * len(notes)
    maxx = max(maxx, minx + 640)   # room for title + legend on narrow panels
    w, h = maxx - minx, maxy - miny
    body = []
    body.append(f'<rect x="{minx}" y="{miny}" width="{w}" height="{h}" fill="{C["bg"]}"/>')
    body.append(f'<text x="{minx+24}" y="{miny+34}" font-size="20" font-weight="700" '
                f'fill="{C["text"]}">{esc(title)}</text>')
    if subtitle:
        body.append(f'<text x="{minx+24}" y="{miny+54}" font-size="12" fill="{C["dim"]}">{esc(subtitle)}</text>')
    body.append(legend_svg(minx + 24, miny + 64))
    # unchanged edges under, changed edges over nodes' edges layer
    body += edge_svgs
    for n in sorted(ns.values(), key=lambda n: n["status"] != "unchanged"):
        body.append(svg_node(n))
    for i, note in enumerate(notes):
        body.append(f'<text x="{minx+24}" y="{maxy - 14 - 18*(len(notes)-1-i)}" font-size="12" '
                    f'font-style="italic" fill="{C["dim"]}">{esc(note)}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{minx} {miny} {w} {h}" '
            f'width="{w}" height="{h}" font-family="Helvetica, Arial, sans-serif">'
            f'<defs>{MARKERS}</defs>{"".join(body)}</svg>')

# ---------------------------------------------------------------- clusters
HUB_DEGREE = 7     # an unchanged step with this many connections (End, first screen…) is a hub
CTX_CAP = 2        # unchanged neighbours shown per direction for each changed step

def change_clusters(nodes, edges, diff):
    """Group changes into small regions. Each region = the changed steps that touch each
    other, plus a little context. Hubs never glue unrelated changes together, and a changed
    step shows at most CTX_CAP unchanged neighbours per direction (the rest are counted)."""
    intrinsic = {t for t, n in nodes.items() if n["status"] in ("added", "removed", "modified")}
    ch_edges = [e for e in edges if e["status"] not in ("unchanged", "moved")
                and e["src"] in nodes and e["dst"] in nodes]
    core = set(intrinsic)
    for e in ch_edges: core |= {e["src"], e["dst"]}
    if not core: return []
    deg = defaultdict(int)
    for e in edges: deg[e["src"]] += 1; deg[e["dst"]] += 1
    hubs = {t for t in core if t not in intrinsic and deg[t] >= HUB_DEGREE}
    parent = {t: t for t in core}
    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]; a = parent[a]
        return a
    def union(a, b): parent[find(a)] = find(b)
    for e in ch_edges:
        if e["src"] not in hubs and e["dst"] not in hubs: union(e["src"], e["dst"])
    for e in edges:
        if e["src"] in intrinsic and e["dst"] in intrinsic: union(e["src"], e["dst"])
    same_button = defaultdict(list)                # the two halves of one rewire (same step, same button)
    for e in ch_edges: same_button[(e["src"], e["iid"])].append(e["dst"])
    for dsts in same_button.values():
        dsts = [d for d in dsts if d not in hubs]
        for a, b in zip(dsts, dsts[1:]): union(a, b)
    comps = defaultdict(set)
    for t in core - hubs: comps[find(t)].add(t)
    def dist(a, b): return abs(nodes[a]["x"] - nodes[b]["x"]) + abs(nodes[a]["y"] - nodes[b]["y"])
    clusters = []
    for comp in sorted(comps.values(), key=lambda c: min(nodes[t]["x"] for t in c)):
        ctx, notes = set(comp), []
        for e in ch_edges:                        # hubs this region's changed lines touch
            if e["src"] in comp and e["dst"] in hubs: ctx.add(e["dst"])
            if e["dst"] in comp and e["src"] in hubs: ctx.add(e["src"])
        for t in sorted(comp & intrinsic):
            for outgoing in (True, False):
                nb = {(e["dst"] if outgoing else e["src"]) for e in edges
                      if (e["src"] if outgoing else e["dst"]) == t} - ctx - {t}
                nb = {n for n in nb if n in nodes}
                keep = sorted(nb, key=lambda n: dist(t, n))[:CTX_CAP]
                ctx |= set(keep)
                if len(nb) > len(keep):
                    notes.append(f'{nodes[t]["name"]}: {len(nb)-len(keep)} more unchanged '
                                 f'{"outgoing" if outgoing else "incoming"} connection(s) not shown')
        for (src, _), dsts in same_button.items():   # pull in the step whose button was rewired, and both targets
            if set(dsts) & comp: ctx |= {src} | set(dsts)
        clusters.append({"changed": sorted(comp), "context": sorted(ctx), "notes": notes[:4],
                         "steps": sorted(comp & intrinsic),
                         "lines": len({(e["src"], e["iid"]) if e["status"].startswith("rewired") else (e["src"], e["iid"], e["dst"])
                                       for e in ch_edges if e["src"] in ctx and e["dst"] in ctx})})
    return clusters

def render_minimap(nodes, edges, clusters, title, plain=False):
    """Where the changes are: the whole flow, gaps closed up, connections drawn, Start and End
    marked. Changed steps are coloured; they carry their name when there are few of them and
    the region number otherwise."""
    ns = {k: dict(v) for k, v in nodes.items()}
    def squeeze(axis, cap):
        vals = sorted({n[axis] for n in ns.values()}); pos, m = 0, {}
        for i, v in enumerate(vals):
            if i: pos += min(v - vals[i - 1], cap)
            m[v] = pos
        for n in ns.values(): n[axis] = m[n[axis]]
    squeeze("x", NODE_W + 70); squeeze("y", 150)
    W = 1600; bw = max(n["x"] for n in ns.values()) + NODE_W
    bh = max(n["y"] + node_height(n) for n in ns.values())
    s = min((W - 80) / bw, 0.6); TOP = 84; H = bh * s + TOP + 36
    col = {"added": C["added"], "removed": C["removed"], "modified": C["modified"]}
    sign = {"added": "+", "removed": "−", "modified": "~"}
    def box(n): return 40 + n["x"] * s, TOP + n["y"] * s, NODE_W * s, max(node_height(n) * s, 16)
    changed = [n for n in ns.values() if n["status"] in col]
    names = len(changed) <= 8
    o = [f'<rect width="{W}" height="{H:.0f}" fill="{C["bg"]}"/>',
         f'<text x="40" y="32" font-size="19" font-weight="700" fill="{C["text"]}">{esc(title)}</text>',
         f'<text x="40" y="54" font-size="13" fill="{C["dim"]}">{sum(1 for k in nodes if k != "start")} steps, start on the left.'
         + ("" if plain else " Green = added, red = removed, orange = changed, grey = unchanged.") + '</text>']
    for e in edges:
        a, b = ns.get(e["src"]), ns.get(e["dst"])
        if not a or not b: continue
        ax, ay, aw, ah = box(a); bx, by, _, bh2 = box(b); ch = e["status"] not in ("unchanged", "moved")
        c = {"added": C["added"], "rewired-new": C["modified"], "removed": C["removed"],
             "rewired-old": C["removed"]}.get(e["status"], "#c4cad1")
        dash = ' stroke-dasharray="5 4"' if e["status"] in ("removed", "rewired-old") else ""
        x1, y1, x2, y2 = ax + aw, ay + ah / 2, bx, by + bh2 / 2
        dx = max(18, abs(x2 - x1) * 0.4) if x2 >= x1 else 26      # lines going back never swing off the picture
        o.append(f'<path d="M{x1:.0f} {y1:.0f} C {x1+dx:.0f} {y1:.0f}, {x2-dx:.0f} {y2:.0f}, {x2:.0f} {y2:.0f}" '
                 f'fill="none" stroke="{c}" stroke-width="{2.2 if ch else 1}"{dash}/>')
    placed = []
    for n in sorted(ns.values(), key=lambda n: n["status"] in col):
        x, y, w, h = box(n); c = col.get(n["status"])
        o.append(f'<rect x="{x:.0f}" y="{y:.0f}" width="{w:.0f}" height="{h:.0f}" rx="4" fill="{c or "#e6e9ed"}"/>')
        if c:
            o.append(f'<text x="{x+w/2:.0f}" y="{y+h/2+5:.0f}" font-size="14" font-weight="700" '
                     f'text-anchor="middle" fill="#fff">{sign[n["status"]]}</text>')
            if names:
                lab = clip(n["name"], 230, 13); ly = y - 8; lw = len(lab) * 7.4
                while any(abs(ly - py) < 15 and x < px + pw and px < x + lw for px, py, pw in placed): ly -= 16
                placed.append((x, ly, lw))
                o.append(f'<text x="{x:.0f}" y="{ly:.0f}" font-size="13" font-weight="600" fill="{c}">{esc(lab)}</text>')
        elif n["kind"] in ("start", "end"):
            o.append(f'<text x="{x+w/2:.0f}" y="{y+h/2+4:.0f}" font-size="11" text-anchor="middle" '
                     f'fill="{C["dim"]}">{"Start" if n["kind"] == "start" else "End"}</text>')
    if not names:
        for i, cl in enumerate(clusters):
            bs = [box(ns[t]) for t in cl["changed"]]
            cx = sum(b[0] + b[2] / 2 for b in bs) / len(bs); cy = min(b[1] for b in bs) - 13
            o.append(f'<circle cx="{cx:.0f}" cy="{cy:.0f}" r="11" fill="{C["text"]}"/><text x="{cx:.0f}" y="{cy+4:.0f}" '
                     f'font-size="12" font-weight="700" text-anchor="middle" fill="#fff">{i+1}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H:.0f}" width="{W}" height="{H:.0f}" '
            f'font-family="Helvetica, Arial, sans-serif">{"".join(o)}</svg>')

def cluster_name(cluster, nodes):
    for st in ("added", "removed", "modified"):
        for tid in cluster["changed"]:
            if nodes[tid]["status"] == st: return nodes[tid]["name"]
    return "connections around " + nodes[cluster["changed"][0]]["name"]

# ---------------------------------------------------------------- screen panels
def craft_tree_order(contents, root="ROOT"):
    """DFS the craft tree -> [(nodeId, depth)]"""
    out = []
    def walk(nid, depth):
        node = contents.get(nid)
        if not node: return
        out.append((nid, depth))
        for ch in node.get("nodes") or []:
            walk(ch, depth + 1)
        for ch in (node.get("linkedNodes") or {}).values():
            walk(ch, depth + 1)
    walk(root, 0)
    known = {nid for nid, _ in out}
    for nid in contents:  # orphans
        if nid not in known:
            out.append((nid, 0))
    return out

def craft_label(node):
    t = (node.get("type") or {}).get("resolvedName") or node.get("displayName") or "?"
    p = node.get("props") or {}
    txt = p.get("children") if isinstance(p.get("children"), str) else p.get("label") or p.get("placeholder") or ""
    return t, (txt or "")


def render_screen_panel(title, old_c, new_c, changes, subtitle="", pixel_png=None, sentences=None):
    """Two columns (old/new) of the craft tree with diff highlighting + prop change list.
    Added/removed screens get a compact single panel (note + render) instead of
    a before/after layout — there is no second side to compare against."""
    colw, rowh, indent = 380, 26, 16
    changed_nodes = set(changes.get("prop_changes") or {})
    added_nodes = set(changes.get("nodes_added") or [])
    removed_nodes = set(changes.get("nodes_removed") or [])

    def col(contents, x0, y0, side):
        parts, y = [], y0
        for nid, depth in craft_tree_order(contents):
            t, txt = craft_label(contents[nid])
            if side == "old":
                st = "removed" if nid in removed_nodes else "modified" if nid in changed_nodes else None
            else:
                st = "added" if nid in added_nodes else "modified" if nid in changed_nodes else None
            fill = {"added": "#e6f4ea", "removed": "#fdecea", "modified": "#fff8e1"}.get(st, "#f6f8fa")
            stroke = C.get(st, C["border"]) if st else C["border"]
            x = x0 + depth * indent
            w = colw - depth * indent
            parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{rowh-5}" rx="5" '
                         f'fill="{fill}" stroke="{stroke}" stroke-width="{1.6 if st else 0.8}"/>')
            label = t + (f'  “{clip(txt, 200, 11)}”' if txt else "")
            parts.append(f'<text x="{x+8}" y="{y+14.5}" font-size="11" fill="{C["text"]}">{esc(clip(label, w-16, 11))}</text>')
            y += rowh
        return parts, y

    rows_old = len(craft_tree_order(old_c)) if old_c else 0
    rows_new = len(craft_tree_order(new_c)) if new_c else 0
    prop_lines = []
    for nid, chs in (changes.get("prop_changes") or {}).items():
        t, txt = craft_label((new_c or old_c).get(nid, {}))
        for (prop, a, b) in chs:
            if a is None:
                prop_lines.append((f'{t} {("“"+clip(txt,120,11)+"”") if txt else nid}', f'+ {prop} = {json.dumps(b)}', "added"))
            elif b is None:
                prop_lines.append((f'{t} {("“"+clip(txt,120,11)+"”") if txt else nid}', f'− {prop} (was {json.dumps(a)})', "removed"))
            else:
                prop_lines.append((f'{t} {("“"+clip(txt,120,11)+"”") if txt else nid}', f'{prop}: {json.dumps(a)} → {json.dumps(b)}', "modified"))
    if sentences is not None:
        import textwrap
        prop_lines = [(ln, "", "modified") for sn in sentences for ln in textwrap.wrap("• " + sn, 128, subsequent_indent="   ")]
    header_h = 78
    body_h = max(rows_old, rows_new) * rowh + 30
    props_h = (len(prop_lines) + 1) * 20 + 20 if prop_lines else 0
    W = 2 * colw + 3 * 24
    # embedded pixel-true render (Descope engine), scaled to panel width
    pix_w = pix_h = 0
    pix_b64 = None
    if pixel_png and os.path.exists(pixel_png):
        import base64
        pw, ph = png_size(pixel_png)
        pix_w = W - 48
        pix_h = int(ph * pix_w / pw)
        with open(pixel_png, "rb") as f:
            pix_b64 = base64.b64encode(f.read()).decode()
    H = header_h + body_h + props_h + (pix_h + 40 if pix_b64 else 0) + 24
    p = [f'<rect width="{W}" height="{H}" fill="{C["bg"]}"/>']
    p.append(f'<text x="24" y="34" font-size="18" font-weight="700" fill="{C["text"]}">{esc(title)}</text>')
    if subtitle:
        p.append(f'<text x="24" y="54" font-size="11" fill="{C["dim"]}">{esc(subtitle)}</text>')
    p.append(f'<text x="24" y="{header_h-6}" font-size="12" font-weight="700" fill="{C["dim"]}">OLD</text>')
    p.append(f'<text x="{24+colw+24}" y="{header_h-6}" font-size="12" font-weight="700" fill="{C["dim"]}">NEW</text>')
    parts, _ = col(old_c, 24, header_h, "old"); p += parts
    parts, _ = col(new_c, 24 + colw + 24, header_h, "new"); p += parts
    y = header_h + body_h
    if prop_lines:
        p.append(f'<text x="24" y="{y}" font-size="12" font-weight="700" fill="{C["text"]}">What changed</text>')
        y += 8
        for (where, what, st) in prop_lines:
            y += 20
            p.append(f'<text x="32" y="{y}" font-size="12" fill="{C["text"] if not what else C[st]}">{esc(where if not what else clip(where, 300, 11))}   '
                     f'<tspan fill="{C["text"]}">{esc(clip(what, 460, 11))}</tspan></text>')
        y += 20
    if pix_b64:
        p.append(f'<text x="24" y="{y+14}" font-size="12" font-weight="700" fill="{C["text"]}">'
                 f'Rendered screen (Descope engine)</text>')
        p.append(f'<image x="24" y="{y+24}" width="{pix_w}" height="{pix_h}" '
                 f'href="data:image/png;base64,{pix_b64}"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
            f'font-family="Helvetica, Arial, sans-serif">{"".join(p)}</svg>')


# ---------------------------------------------------------------- tables (blocks)

def eh_str(e):
    if e is None: return "—"
    s = e.get("errorHandlingType", "?")
    if e.get("errorMessage"): s += f' msg="{e["errorMessage"]}"'
    return s

# ---------------------------------------------------------------- summary.md

# ---------------------------------------------------------------- main
def write_svg_png(svg, outdir, name, png=False):
    with open(os.path.join(outdir, name + ".svg"), "w") as f:
        f.write(svg)
    return name + ".svg"


# ================================================================ v3: one row per human-level change
NAMES = {}          # optional id -> name for connectors and roles (--names)
MANY_REGIONS, MAX_REGIONS, MAX_SCREENS = 12, 25, 6   # above MANY the diagrams are grouped under one dropdown; above MAX none are drawn

def words(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(s))
    return re.sub(r"[-_.]+", " ", s).strip().lower()

def show(v, n=110):
    """A setting's value the way a person would say it."""
    if isinstance(v, dict) and "value" in v: v = v["value"]
    elif isinstance(v, dict) and set(v) <= {"type"}: v = None
    if _empty(v) and v is not False: return "not set"
    if v is True: return "on"
    if v is False: return "off"
    if isinstance(v, str):
        v = re.sub(r"\s+", " ", v).strip()
        return "“" + (v if len(v) <= n else v[:n - 1] + "…") + "”"
    t = json.dumps(v, ensure_ascii=False)
    return t if len(t) <= n else t[:n - 1] + "…"

def named(i): return NAMES.get(i) or str(i)

def what_it_does(t):
    ty, a, args = t.get("type"), t.get("action") or "", t.get("arguments") or {}
    def g(k):
        v = args.get(k); return v.get("value") if isinstance(v, dict) else v
    if ty == "screen": return "shows a screen"
    if ty == "condition":
        return "branches: " + ", ".join(str(c.get("name") or "otherwise") for c in t.get("conditions") or [])
    if ty == "flow": return f"runs the subflow {g('flowId')}"
    if node_kind(t) == "connector":
        bits = " ".join(str(x) for x in (g("templateId"), g("command")) if x)
        ep = next((x.get("value") for x in g("args") or [] if isinstance(x, dict) and x.get("key") in ("endpoint", "url") and x.get("value")), "") if isinstance(g("args"), list) else ""
        cid = g("connectorId") or t.get("connectorId")
        bits = bits or " ".join(str(x) for x in (t.get("connectorTemplate"), t.get("action") if t.get("action") != "connector" else "") if x)
        return (f"calls the connector {named(cid)}" if cid else "calls a connector") + (f" ({(bits + ' ' + str(ep)).strip()})" if bits or ep else "")
    if a == "user-add-roles": return "adds the role " + ", ".join(named(r) for r in g("roles") or [])
    if a in END_ACTIONS: return "ends the flow, user signed in"
    return {"scriptlet": "runs a script", "generate-audit-event": "writes an audit event"}.get(a, words(a)) if a else "step"

def via(flow, tid, iid):
    """The button / branch / outcome a connection leaves from, in words."""
    if iid in ("", None): return ""
    if iid == "ELSE": return "otherwise"
    if iid == "success": return "on success"
    lab = interaction_label(flow, flow["tasks"].get(tid) or {}, iid)
    if lab == iid:
        return "a button" if re.fullmatch(r"[A-Za-z0-9_-]{8,14}", iid) and re.search(r"[A-Z0-9_-]", iid) else words(iid)
    return f"“{lab}”"

def comp_text(node):
    t, txt = craft_label(node)
    return words(t) + (f" “{txt.strip()[:40]}”" if txt and txt.strip() else "")

def screen_names(flow):
    out = {}
    for t in flow["tasks"].values():
        if t.get("screenId"): out.setdefault(t["screenId"], t.get("name") or t["screenId"])
    return out

def pair_screens(old, new):
    """Two projects can hold the same screen under different ids, because each made its own copy.
    When the same step points at a different screen id on each side, treat the two as one screen,
    so its contents are compared instead of being reported as one screen removed and one added."""
    pairs = {}
    for tid, t in new["tasks"].items():
        a, b = (old["tasks"].get(tid) or {}).get("screenId"), t.get("screenId")
        if a and b and a != b and a in old["screens"] and b in new["screens"] \
                and b not in old["screens"] and a not in new["screens"] and a not in pairs:
            pairs[a] = b
    for a, b in pairs.items():
        old["screens"][b] = old["screens"].pop(a)
        if a in old["screen_interactions"]: old["screen_interactions"][b] = old["screen_interactions"].pop(a)
        for t in old["tasks"].values():
            if t.get("screenId") == a: t["screenId"] = b
    return {b: a for a, b in pairs.items()}        # new id -> the id it has on the old side

def describe_rows(old, new, diff, nodes):
    """Turn the raw diff into rows a reviewer reads: kind, where, before, after.
    One row per thing a person did: inserting a step is one row, not a step plus two lines."""
    td, ed = diff["tasks"], diff["edges"]; rows, renamed = [], []
    seen = defaultdict(int)
    for n_ in nodes.values(): seen[n_["name"]] += 1
    nm = lambda t: (nodes[t]["name"] + (f" (step {t})" if seen[nodes[t]["name"]] > 1 else "")) if t in nodes else str(t)
    def hop(flow, r, dst):    # "Step · “Button” → Target", so two buttons going to the same place stay two entries
        v = via(flow, r["src"], r["interactionId"])
        return f'{nm(r["src"])}' + (f" · {v}" if v and v != "on success" else "") + f" → {nm(dst)}"
    def R(kind, where, before="", after="", steps=(), **kw):
        rows.append(dict(kind=kind, where=where, before=before, after=after, steps=list(steps), **kw))
    e_add, e_rem = {tuple(e) for e in ed["added"]}, {tuple(e) for e in ed["removed"]}
    rew = list(ed["rewired"]); used = set()
    uniq = lambda xs: list(dict.fromkeys(xs))
    for t in td["added"]:
        ins = [(i, r) for i, r in enumerate(rew) if r["new"] == t and i not in used]
        frm = uniq([nm(r["src"]) for _, r in ins] + [nm(e[0]) for e in sorted(e_add) if e[2] == t])
        to = uniq(nm(e[2]) for e in sorted(e_add) if e[0] == t)
        path = (", ".join(frm[:3]) + " → " if frm else "") + nm(t) + (" → " + ", ".join(to[:3]) if to else "")
        R("Added step", nm(t), "\n".join(uniq(hop(old, r, r["old"]) for _, r in ins)[:4]),
          f"{path}\n{what_it_does(new['tasks'].get(t) or {})}", [t] + [r["src"] for _, r in ins])
        used |= {i for i, _ in ins}; e_add -= {e for e in e_add if t in (e[0], e[2])}
    for t in td["removed"]:
        outs = [(i, r) for i, r in enumerate(rew) if r["old"] == t and i not in used]
        frm = uniq([nm(r["src"]) for _, r in outs] + [nm(e[0]) for e in sorted(e_rem) if e[2] == t])
        to = uniq(nm(e[2]) for e in sorted(e_rem) if e[0] == t)
        path = (", ".join(frm[:3]) + " → " if frm else "") + nm(t) + (" → " + ", ".join(to[:3]) if to else "")
        R("Removed step", nm(t), f"{path}\n{what_it_does(old['tasks'].get(t) or {})}",
          "\n".join(uniq(hop(new, r, r["new"]) for _, r in outs)[:4]) or "gone", [t] + [r["src"] for _, r in outs])
        used |= {i for i, _ in outs}; e_rem -= {e for e in e_rem if t in (e[0], e[2])}
    for i, r in enumerate(rew):
        if i in used: continue
        R("Rewired", f'{nm(r["src"])} · {via(new, r["src"], r["interactionId"])}'.rstrip(" ·"), "→ " + nm(r["old"]), "→ " + nm(r["new"]),
          [r["src"], r["old"], r["new"]])
    for s, i, d in sorted(e_add):
        R("New connection", f"{nm(s)} · {via(new, s, i)}".rstrip(" ·"), "", "→ " + nm(d), [s, d])
    for s, i, d in sorted(e_rem):
        R("Removed connection", f"{nm(s)} · {via(old, s, i)}".rstrip(" ·"), "→ " + nm(d), "", [s, d])
    for t, fields in td["modified"].items():
        if "name" in fields:
            renamed.append((old["tasks"][t].get("name", t), new["tasks"][t].get("name", t)))
    for t, changes in td.get("field_changes", {}).items():
        flat = []
        for path, a, b in changes:
            if path == "arguments" and (isinstance(a, dict) or isinstance(b, dict)):
                flat += [[f"arguments.{k}", (a or {}).get(k), (b or {}).get(k)] for k in sorted(set(a or {}) | set(b or {}))]
            else: flat.append([path, a, b])
        for path, a, b in flat:
            p = [x for x in path.split(".") if x]
            if not p or p[0] == "name": continue
            if p[-1] in ("value",): p = p[:-1]
            src = p[-1] == "type" and len(p) > 1
            if src: p = p[:-1]
            key = p[-1] if p[0] == "arguments" and len(p) > 1 else " ".join(p)
            big = lambda v: isinstance(v, str) and (v.count("\n") > 2 or len(v) > 400)
            if "script" in key.lower() or big(a) or big(b):
                ln = lambda v: "none" if not isinstance(v, str) or not v.strip() else f"{v.count(chr(10)) + 1} lines"
                R("Script", f"{nm(t)} · {words(key)}", ln(a), ln(b), [t])
            else:
                R("Setting", f"{nm(t)} · {words(key)}" + (" (where the value comes from)" if src else ""), show(a), show(b), [t])
    for t, entries in diff["conditions"].items():
        if t in td["added"] or t in td["removed"]: continue
        for e in entries:
            o_, n_ = " and ".join(e.get("old") or []), " and ".join(e.get("new") or [])
            if e["status"] == "modified" and e.get("renamed_from") and str(e["renamed_from"]).strip() != str(e["branch"]).strip():
                R("Renamed branch", nm(t), f"“{e['renamed_from']}”", f"“{e['branch']}”", [t])
            if o_.strip() != n_.strip() or e["status"] != "modified":
                R("Condition", f"{nm(t)} · branch “{e['branch']}”", o_ or ("" if e["status"] == "added" else "otherwise"),
                  n_ or ("removed" if e["status"] == "removed" else "otherwise"), [t])
    for r in diff["errors"]:
        if r["task"] in td["added"] or r["task"] in td["removed"]: continue
        R("Error handling", f'{r["taskName"]} · {words(r["error"])}', eh_str(r["old"]), eh_str(r["new"]), [r["task"]])
    def reach(flow):
        seen_, todo = set(), [flow.get("startTask") or "start", "start"]
        while todo:
            c = todo.pop()
            if c in seen_ or c not in flow["tasks"]: continue
            seen_.add(c); todo += [d for s_, _, d in flow["edges"] if s_ == c]
        return seen_
    lost = (reach(old) & set(new["tasks"])) - reach(new)
    for t in sorted(lost, key=lambda t: nm(t)):
        R("Now unreachable", nm(t), "part of the flow", "nothing leads to this step any more", [t])
    sn_new, sn_old = screen_names(new), screen_names(old)
    for sid in diff["screens"]["added"]:
        if not any(t in td["added"] for t, x in new["tasks"].items() if x.get("screenId") == sid) or True:
            R("New screen", sn_new.get(sid, sid), "", f'{len(new["screens"].get(sid) or {}) - 1} components', sid=sid)
    for sid in diff["screens"]["removed"]:
        R("Removed screen", sn_old.get(sid, sid), f'{len(old["screens"].get(sid) or {}) - 1} components', "", sid=sid)
    for sid, ch in diff["screens"]["modified"].items():
        sname = sn_new.get(sid) or sn_old.get(sid) or sid; co, cn = old["screens"][sid], new["screens"][sid]
        for nid in ch["nodes_added"]:
            if (cn[nid].get("type") or {}).get("resolvedName") == "Container" and cn[nid].get("nodes"): continue
            R("Screen · added", f"{sname} · {comp_text(cn[nid])}", "", "added", sid=sid, comp=nid)
        for nid in ch["nodes_removed"]:
            if (co[nid].get("type") or {}).get("resolvedName") == "Container" and co[nid].get("nodes"): continue
            R("Screen · removed", f"{sname} · {comp_text(co[nid])}", "was here", "", sid=sid, comp=nid)
        for nid, props in ch["prop_changes"].items():
            cname = words(craft_label(cn[nid])[0])
            for prop, a, b in props:
                q = lambda v: "" if _empty(v) else show(v) if isinstance(v, (str, bool)) else json.dumps(v)[:90]
                if prop in ("children", "label", "placeholder", "title", "helper-text"):
                    R("Screen · text", f"{sname} · {cname}" + ("" if prop == "children" else f" {prop}"), q(a), q(b), sid=sid, comp=nid)
                elif prop.startswith("data-password-policy-message-"):
                    R("Screen · message", f"{sname} · {cname} · password rule “{prop.rsplit('-', 1)[1]}”", q(a), q(b), sid=sid, comp=nid)
                elif prop.startswith("data-errormessage-"):
                    R("Screen · message", f"{sname} · {cname} · validation ({words(prop[18:])})", q(a), q(b), sid=sid, comp=nid)
                elif prop == "<hidden>": R("Screen · visibility", f"{sname} · {comp_text(cn[nid])}", "hidden" if a else "shown", "hidden" if b else "shown", sid=sid, comp=nid)
                elif prop == "<nodes>": R("Screen · order", f"{sname} · {cname}", "", "contents re-ordered", sid=sid, comp=nid)
                elif prop == "<parent>": R("Screen · moved", f"{sname} · {comp_text(cn[nid])}", "", "moved to another container", sid=sid, comp=nid)
                elif prop == "aria-label": R("Screen · accessibility", f"{sname} · {comp_text(cn[nid])} · screen-reader label", q(a), q(b), sid=sid, comp=nid)
                else: R("Screen · " + ("link" if prop in ("href", "target") else "style"), f"{sname} · {comp_text(cn[nid])} · {words(prop.strip('<>'))}", q(a), q(b), sid=sid, comp=nid)
    return rows, renamed

def main():
    global NAMES, LEGEND_MOVED
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old"); ap.add_argument("new"); ap.add_argument("-o", "--out", default="flow-diff")
    ap.add_argument("--theme", help="theme.json of the target project, for true-to-brand screen renders")
    ap.add_argument("--names", help="JSON file {id: name} for connectors and roles")
    ap.add_argument("--no-screens", action="store_true", help="skip rendering screens (no node / Chrome needed)")
    args = ap.parse_args()
    if args.names: NAMES = json.load(open(args.names))
    LEGEND_MOVED = False
    raw_old, raw_new = load_flow(args.old), load_flow(args.new)
    for raw in (raw_old, raw_new):          # connector and role names travel with the flow file
        for kind in ("connectors", "roles"):
            for name, ident in ((raw.get("references") or {}).get(kind) or {}).items():
                NAMES.setdefault(ident, name)
    old, new = normalize(raw_old), normalize(raw_new)
    old_ids = pair_screens(old, new)
    real = lambda f: [t for t in f["tasks"] if t != "start"]
    status = "new" if not real(old) else "deleted" if not real(new) else "changed"
    diff = build_diff(old, new); nodes, edges = build_render_model(old, new, diff)
    for t, f in diff["tasks"]["modified"].items():           # a rename alone is not drawn as a change
        if set(f) <= {"name", "screen"} and t in nodes: nodes[t]["status"] = "unchanged"   # nor is an edit inside its screen
    os.makedirs(args.out, exist_ok=True)
    for f in os.listdir(args.out):
        if re.match(r"^\d\d-.*\.(png|svg)$", f) or f in ("summary.md", "diff.json", "changes.json", ".screens-result.json"):
            os.remove(os.path.join(args.out, f))
    fid = re.sub(r"\.json$", "", os.path.basename(os.path.normpath(args.new if status != "deleted" else args.old)))
    man = {"flowId": fid, "status": status, "steps": len(real(new) or real(old)), "rows": [], "renamed": [], "moved": 0,
           "map": None, "regions": [], "screens": [], "too_big": False, "warnings": []}
    cv = diff["componentsVersion"]
    def ver(v): return tuple(int(x) for x in re.findall(r"\d+", v or "0"))
    if status == "changed" and cv["old"] and cv["new"] and ver(cv["new"]) < ver(cv["old"]):
        man["warnings"].append(f'Components version goes DOWN: {cv["old"]} → {cv["new"]}.')
    sids = []
    if status in ("new", "deleted"):
        flow = new if status == "new" else old
        for n in nodes.values(): n["status"] = "unchanged"
        for e in edges: e["status"] = "unchanged"
        man["screens_total"] = len(flow["screens"])
        if len(nodes) <= 40:
            svg = render_graph(nodes, edges, f'{"New" if status == "new" else "Deleted"} flow: {fid}', f'{man["steps"]} steps', compact=False)
            man["map"] = write_svg_png(render_minimap(nodes, edges, [], f'{"New" if status == "new" else "Deleted"} flow · {fid}', plain=True), args.out, "00-map", False)
        man["step_names"] = [nodes[t]["name"] for t in sorted(nodes, key=lambda t: (nodes[t]["x"], nodes[t]["y"])) if t != "start"]
        sn = screen_names(flow)
        order = sorted(flow["screens"], key=lambda s_: sn.get(s_, s_))
        sids = order[:MAX_SCREENS] if status == "new" else []
        man["screens_skipped"] = [sn.get(s_, s_) for s_ in order[MAX_SCREENS:]] if status == "new" else []
    else:
        rows, renamed = describe_rows(old, new, diff, nodes)
        man["rows"], man["renamed"], man["moved"] = rows, renamed, len(diff["tasks"]["moved"])
        clusters = change_clusters(nodes, edges, diff)
        td = diff["tasks"]
        man["counts"] = {"added": len(td["added"]), "removed": len(td["removed"]),
                         "changed": sum(1 for f in td["modified"].values() if not set(f) <= {"name", "screen"}),
                         "connections": len(diff["edges"]["rewired"]) + len(diff["edges"]["added"]) + len(diff["edges"]["removed"]),
                         "screens": len(diff["screens"]["modified"]), "screens_new": len(diff["screens"]["added"]),
                         "screens_removed": len(diff["screens"]["removed"])}
        man["areas"] = len(clusters)
        man["many"] = MANY_REGIONS < len(clusters) <= MAX_REGIONS
        man["too_big"] = len(clusters) > MAX_REGIONS
        if clusters and (len(clusters) >= 2 or man["too_big"]):   # numbers on the map only when there are diagrams to match
            man["map"] = write_svg_png(render_minimap(nodes, edges, [] if man["too_big"] else clusters, f"Where the changes are · {fid}"), args.out, "00-map", False)
        if not man["too_big"]:
            for i, cl in enumerate(clusters):
                mine = [r for r in rows if set(r["steps"]) & set(cl["changed"])]
                head = f'{mine[0]["kind"]}: {mine[0]["where"]}' if mine else cluster_name(cl, nodes)
                title = (head if len(head) <= 64 else head[:63] + "…") + (f" (+{len(mine) - 1} more)" if len(mine) > 1 else "")
                structural = bool(cl["lines"]) or any(nodes[t]["status"] in ("added", "removed") for t in cl["changed"])
                bits = [f'{len(cl["steps"])} changed step{"s" * (len(cl["steps"]) != 1)}'] * bool(cl["steps"]) + \
                       [f'{cl["lines"]} changed connection{"s" * (cl["lines"] != 1)}'] * bool(cl["lines"])
                svg = render_graph(nodes, edges, f"{i + 1} · {title}", ", ".join(bits) or "context", only_ids=set(cl["context"]), compact=True, notes=cl["notes"])
                if svg: man["regions"].append({"file": write_svg_png(svg, args.out, f"10-region-{i + 1:02d}", False), "title": title, "structural": structural})
        sids = (list(diff["screens"]["modified"]) + diff["screens"]["added"] + diff["screens"]["removed"])
        sn = {**screen_names(old), **screen_names(new)}
    # screens: render, keep the picture only when the screen looks different
    res = {}
    todo = sids[:MAX_SCREENS]
    if todo and not args.no_screens:
        import subprocess
        hl = {}
        for sid in todo:
            ch = diff["screens"]["modified"].get(sid, {})
            hl[sid] = {"added": ch.get("nodes_added", []), "removed": ch.get("nodes_removed", []),
                       "changed": [k for k in ch.get("prop_changes", {}) if k != "ROOT"], "oldId": old_ids.get(sid, sid)}
        cp = os.path.join(args.out, ".screens.json"); json.dump(hl, open(cp, "w"))
        here = os.path.dirname(os.path.abspath(__file__))
        cmd = ["node", os.path.join(here, "screens.js"), os.path.abspath(args.old) if status != "new" else "-",
               os.path.abspath(args.new) if status != "deleted" else "-", os.path.abspath(args.out), os.path.abspath(cp)] + \
              ([os.path.abspath(args.theme)] if args.theme and os.path.exists(args.theme) else [])
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        rp = os.path.join(args.out, ".screens-result.json")
        if r.returncode == 0 and os.path.exists(rp): res = json.load(open(rp))
        else: man["warnings"].append("Screens could not be rendered: " + (r.stderr.strip().splitlines() or ["error"])[-1][:160])
        for f in (cp, rp):
            if os.path.exists(f): os.remove(f)
    for sid in sids:
        st = "added" if sid in diff["screens"]["added"] else "removed" if sid in diff["screens"]["removed"] else "modified"
        if status in ("new", "deleted"): st = status
        entry = {"sid": sid, "name": sn.get(sid, sid), "status": st, "image": (res.get(sid) or {}).get("file"),
                 "visible": (res.get(sid) or {}).get("visible", []), "rendered": sid in res, "tree": None}
        if st == "modified":
            mine = [r for r in man["rows"] if r.get("sid") == sid]
            sent = [f'{r["where"].split(" · ", 1)[-1]}: ' + (f'{r["before"]} → {r["after"]}' if r["before"] and r["after"] else r["after"] or f'removed ({r["before"]})') for r in mine]
            svg = render_screen_panel(f'Screen: {entry["name"]}', old["screens"].get(sid), new["screens"].get(sid),
                                      diff["screens"]["modified"][sid], sentences=sent)
            entry["tree"] = write_svg_png(svg, args.out, f"20-screen-{len(man['screens']) + 1:02d}", False)
        man["screens"].append(entry)
    vis = {(s["sid"], c) for s in man["screens"] for c in s["visible"]}
    for r in man["rows"]:                                    # mark screen changes a picture cannot show
        if r.get("sid") and r.get("comp") and r["kind"] not in ("Screen · added", "Screen · removed"):
            r["visible"] = (r["sid"], r["comp"]) in vis
    if status == "changed" and not man["rows"] and not man["renamed"]:
        man["status"] = "layout" if man["moved"] else "unchanged"
    json.dump(diff, open(os.path.join(args.out, "diff.json"), "w"), indent=1, sort_keys=True)
    json.dump(man, open(os.path.join(args.out, "changes.json"), "w"), indent=1, ensure_ascii=False)
    print(f'✓ {fid}: {man["status"]}, {len(man["rows"])} changes, {len(man["regions"])} regions, '
          f'{sum(1 for s in man["screens"] if s["image"])} screen pictures → {args.out}/')

if __name__ == "__main__":
    main()
