#!/usr/bin/env python3
"""Promote Descope flows between projects through git, one flow at a time.

Each flow lives in git as flows/<env>/<flow-id>.json, exactly as
GET /v1/mgmt/flow returns it. POST /v1/mgmt/flow imports that file into another
project and maps its connectors and roles onto that project's own, by name.

That endpoint never fails on something it can't map: a missing connector keeps
the source's ID, a missing role is dropped, a call to a missing subflow is
accepted. So `check` runs before anything is written, on the PR and again in
the deploy.

Commands
  stage   copy flows from a source (a project, or another flows/<env> folder)
          into flows/<env>/ and write the PR description
  check   check flows/<env>/ against the target project; write nothing
  deploy  check, then import every flow in flows/<env>/ (subflows first) and
          delete the flows whose files were removed since --base

Env: DESCOPE_MANAGEMENT_KEY, DESCOPE_BASE_URL (optional), GITHUB_STEP_SUMMARY
Only the Python 3 standard library is needed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = os.environ.get("DESCOPE_BASE_URL", "https://api.descope.com").rstrip("/")


# --------------------------------------------------------------------------- API
class Api:
    def __init__(self, project):
        need_project(project)
        key = os.environ.get("DESCOPE_MANAGEMENT_KEY")
        if not key:
            fail("DESCOPE_MANAGEMENT_KEY is not set")
        self.project, self.key = project, key

    def call(self, method, path, body=None, query=None):
        url = BASE_URL + path + ("?" + urllib.parse.urlencode(query) if query else "")
        req = urllib.request.Request(
            url, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.project}:{self.key}",
                     "Content-Type": "application/json",
                     # the API edge rejects urllib's default User-Agent
                     "User-Agent": "descope-flows-cicd/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")
            if method == "GET" and (e.code == 404 or "E111841" in msg):  # flow not found
                return None
            fail(f"{method} {path} on project {self.project} failed: HTTP {e.code}: {msg}")

    def get_flow(self, fid):
        return self.call("GET", "/v1/mgmt/flow", query={"id": fid})

    def set_flow(self, flow):
        self.call("POST", "/v1/mgmt/flow", body=flow)

    def delete_flow(self, fid):
        self.call("DELETE", "/v1/mgmt/flow", query={"id": fid})

    def flow_ids(self):
        return {f["id"] for f in (self.call("POST", "/v1/mgmt/flow/list", body={}) or {}).get("flows", [])}

    def connector_names(self):
        return {c["name"] for c in (self.call("GET", "/v1/mgmt/connector/all") or {}).get("connectors", [])}

    def role_names(self):
        roles = (self.call("GET", "/v1/mgmt/role/all") or {}).get("roles", [])
        return {r["name"] for r in roles if not r.get("tenantId")}


# --------------------------------------------------------------------------- helpers
VARIABLES_PAGE = "Settings → Secrets and variables → Actions → Variables"


def need_project(project):
    """Stop when a project ID is missing, instead of calling Descope with the wrong one.

    The workflows pass 'unset:<VARIABLE>' when a repository variable is empty.
    """
    project = (project or "").strip()
    if project.startswith("unset:"):
        fail(f"The repository variable {project[6:]} is not set. Add it under {VARIABLES_PAGE}.")
    if not project:
        fail("No project ID was given. Set DEV_PROJECT_ID, STAGING_PROJECT_ID and "
             f"PRODUCTION_PROJECT_ID under {VARIABLES_PAGE}.")


def fail(msg, code=1):
    for line in msg.splitlines() or [msg]:
        print(f"::error::{line}")
    summary(f"### ❌ {msg}")
    sys.exit(code)


def summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def parse_list(s):
    return [x for x in re.split(r"[\s,]+", s or "") if x]


def serialize(flow):
    return json.dumps(flow, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def flow_path(d, fid):
    return os.path.join(d, f"{fid}.json")


def read_dir(d):
    out = {}
    if os.path.isdir(d):
        for name in sorted(os.listdir(d)):
            if name.endswith(".json"):
                p = os.path.join(d, name)
                try:
                    with open(p) as f:
                        out[name[:-5]] = json.load(f)
                except ValueError as e:
                    fail(f"{p} is not valid JSON: {e}")
    return out


def subflows(flow):
    """IDs of the flows this flow calls (steps of type `flow`)."""
    out = set()
    for t in ((flow or {}).get("contents", {}).get("tasks") or {}).values():
        if t.get("type") == "flow":
            v = (t.get("arguments", {}).get("flowId") or {}).get("value")
            if isinstance(v, str) and v:
                out.add(v)
    return out


def connector_step_ids(flow):
    out = set()
    for t in ((flow or {}).get("contents", {}).get("tasks") or {}).values():
        if t.get("action") == "connector":
            v = (t.get("arguments", {}).get("connectorId") or {}).get("value")
            if isinstance(v, str) and v:
                out.add(v)
    return out


def import_order(flows):
    """Subflows before the flows that call them; a cycle is just imported."""
    order, done, active = [], set(), set()

    def visit(fid):
        if fid in done or fid in active:
            return
        active.add(fid)
        for s in sorted(subflows(flows[fid]) & set(flows)):
            visit(s)
        active.discard(fid)
        done.add(fid)
        order.append(fid)

    for fid in sorted(flows):
        visit(fid)
    return order


def removed_since(d, base):
    """Flow ids whose file under d was deleted between base and HEAD."""
    if not base or set(base) == {"0"}:
        return set()
    r = subprocess.run(["git", "diff", "--name-only", "--diff-filter=D", "--no-renames", base, "HEAD", "--", d],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"::warning::could not diff against {base}: {r.stderr.strip()}; no deletes will run")
        return set()
    return {os.path.basename(p)[:-5] for p in r.stdout.split() if p.endswith(".json")} - set(read_dir(d))


# --------------------------------------------------------------------------- stage
def cmd_stage(a):
    dest = a.dir.rstrip("/")
    os.makedirs(dest, exist_ok=True)
    if a.source_project is not None:
        api = Api(a.source_project)
        src_name = (f"{a.source_name} (project `{a.source_project}`)" if a.source_name
                    else f"project `{a.source_project}`")
        get = api.get_flow
        all_ids = api.flow_ids
    else:
        src_dir = a.source_dir.rstrip("/")
        if os.path.abspath(src_dir) == os.path.abspath(dest):
            fail("source and destination are the same folder")
        src_flows = read_dir(src_dir)
        src_name = f"`{src_dir}/`"
        get = src_flows.get
        all_ids = lambda: set(src_flows)

    requested = parse_list(a.flows)
    all_mode = requested == ["all"]
    if not requested:
        fail("no flows given")
    if all_mode:
        requested = sorted(all_ids())

    existing = {}
    for fid in os.listdir(dest):
        if fid.endswith(".json"):
            with open(os.path.join(dest, fid)) as f:
                existing[fid[:-5]] = f.read()

    lines, errors, warnings, staged, deleted = [], [], [], set(), []

    def stage(fid, depth, chain):
        pad = "  " * depth
        if fid in staged:
            lines.append(f"{pad}- `{fid}`: listed above")
            return
        flow = get(fid)
        if flow is None:
            if depth == 0 and fid in existing:
                os.remove(flow_path(dest, fid))
                deleted.append(fid)
                lines.append(f"{pad}- `{fid}`: 🗑 **deleted**, no longer in {src_name}")
            elif depth == 0:
                errors.append(f"`{fid}` doesn't exist in {src_name}")
            else:
                msg = f"`{chain[-1]}` calls subflow `{fid}`, which doesn't exist in {src_name}"
                if a.allow_missing_subflows:
                    warnings.append(msg)
                    lines.append(f"{pad}- `{fid}` (subflow): ⚠ missing in {src_name}")
                else:
                    errors.append(msg)
            return
        text = serialize(flow)
        status = "new" if fid not in existing else ("unchanged" if existing[fid] == text else "changed")
        with open(flow_path(dest, fid), "w") as f:
            f.write(text)
        staged.add(fid)
        mark = {"new": "✚ new", "changed": "✎ changed", "unchanged": "unchanged"}[status]
        lines.append(f"{pad}- `{fid}`{' (subflow)' if depth else ''}: {mark}")
        for s in sorted(subflows(flow)):
            if s in chain:
                lines.append(f"{pad}  - `{s}`: calls back into `{s}` (loop), skipped")
            elif a.include_subflows:
                stage(s, depth + 1, chain + [fid])
            else:
                lines.append(f"{pad}  - `{s}` (subflow): not included, Include subflows is off")

    for fid in requested:
        stage(fid, 0, [])

    body = [f"### Flow promotion from {src_name}", "",
            f"Include subflows: **{'on' if a.include_subflows else 'off'}**", "", *lines]
    if warnings:
        body += ["", "### ⚠ Already broken in the source (not changed by this PR)", *[f"- {w}" for w in warnings]]
    if errors:
        body += ["", "### ❌ Problems", *[f"- {e}" for e in errors]]
    text = "\n".join(body) + "\n"
    print(text)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    if errors:
        fail("Nothing was staged:\n" + "\n".join(errors), 2)


# --------------------------------------------------------------------------- check / deploy
def run_checks(api, d, deleted, tname="the target"):
    flows = read_dir(d)
    conns, roles, target = api.connector_names(), api.role_names(), api.flow_ids()
    available = (target - deleted) | set(flows)
    problems = []
    for fid, f in sorted(flows.items()):
        # A flow that is already exactly what the target runs won't be written, so
        # whatever state it is in is not this change's doing.
        if fid in target and not (subflows(f) & deleted) and api.get_flow(fid) == f:
            continue
        if f.get("flowId") not in (None, fid):
            problems.append(f"`{fid}.json` contains flow `{f.get('flowId')}`; the file name must match the flow ID")
        refs = f.get("references") or {}
        for name in sorted(refs.get("connectors") or {}):
            if name not in conns:
                problems.append(f"`{fid}`: connector \"{name}\" doesn't exist in {tname}. Create it there with the same name")
        mapped = set((refs.get("connectors") or {}).values())
        for cid in sorted(connector_step_ids(f) - mapped):
            problems.append(f"`{fid}`: a connector step uses `{cid}`, which isn't listed in the flow's references, "
                            "so it can't be mapped. Re-export the flow from its source")
        for name in sorted(refs.get("roles") or {}):
            if name not in roles:
                problems.append(f"`{fid}`: role \"{name}\" doesn't exist in {tname}. Create it there with the same name")
        for s in sorted(subflows(f) - available):
            if s in deleted:
                problems.append(f"`{s}` can't be deleted: `{fid}` still calls it as a subflow. "
                                f"Keep `{s}`, or promote a version of `{fid}` that no longer calls it")
            else:
                problems.append(f"`{fid}`: calls subflow `{s}`, which isn't in {tname} or in this folder. "
                                f"Promote `{s}` too")
    if deleted:
        for tid in sorted(target - deleted - set(flows)):
            calls = subflows(api.get_flow(tid)) & deleted
            for s in sorted(calls):
                problems.append(f"`{s}` can't be deleted: `{tid}` in {tname} still calls it as a subflow")
    return flows, problems


def cmd_check(a, deploy=False):
    d = a.dir.rstrip("/")
    api = Api(a.project)
    deleted = removed_since(d, a.base)
    tname = a.name or "the target"
    flows, problems = run_checks(api, d, deleted, tname)
    tlabel = f"{a.name} (project `{a.project}`)" if a.name else f"`{a.project}`"
    head = (f"## {'Deploy' if deploy else 'Check'}: `{d}/` → {tlabel}\n\n"
            f"{len(flows)} flow(s)" + (f", deleting {', '.join(f'`{x}`' for x in sorted(deleted))}" if deleted else ""))
    print(head)
    summary(head)
    if problems:
        fail("Nothing was written. Fix these and re-run:\n" + "\n".join(problems), 2)
    if not deploy:
        summary("\n✅ All checks passed.")
        print("All checks passed.")
        return
    done, same = [], []
    live_ids = api.flow_ids()
    for fid in import_order(flows):
        # A flow that is already exactly what git holds is left alone, so pulling an
        # environment's own flows into git (hydrate) changes nothing on deploy.
        if fid in live_ids and api.get_flow(fid) == flows[fid]:
            same.append(fid)
            print(f"unchanged {fid}")
            continue
        try:
            api.set_flow(flows[fid])
        except SystemExit:
            summary(f"\nImported before the failure: {', '.join(done) or 'none'}. Re-run the deploy once fixed.")
            raise
        done.append(fid)
        print(f"imported {fid}")
    target = api.flow_ids()
    gone = []
    for fid in sorted(deleted & target):
        api.delete_flow(fid)
        gone.append(fid)
        print(f"deleted {fid}")
    summary("\n✅ Imported (subflows first): " + (", ".join(f"`{x}`" for x in done) or "nothing")
            + (f"\n\nAlready identical in the target, left alone: {len(same)}" if same else "")
            + ("\n\n🗑 Deleted: " + ", ".join(f"`{x}`" for x in gone) if gone else ""))


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stage")
    src = s.add_mutually_exclusive_group(required=True)
    src.add_argument("--source-project", help="export flows from this project")
    src.add_argument("--source-dir", help="copy flows from this folder, e.g. flows/staging")
    s.add_argument("--source-name", default="", help="environment name shown in messages, e.g. Dev")
    s.add_argument("--dir", required=True, help="destination folder, e.g. flows/staging")
    s.add_argument("--flows", required=True, help="flow IDs (comma or space separated) or 'all'")
    s.add_argument("--include-subflows", action=argparse.BooleanOptionalAction, default=True)
    s.add_argument("--allow-missing-subflows", action="store_true",
                   help="hydrate: a call to a subflow that doesn't exist is reported, not an error")
    s.add_argument("--out", help="write the PR description here")
    for name in ("check", "deploy"):
        c = sub.add_parser(name)
        c.add_argument("--project", required=True, help="target project ID")
        c.add_argument("--name", default="", help="environment name shown in messages, e.g. Staging")
        c.add_argument("--dir", required=True, help="flows folder, e.g. flows/staging")
        c.add_argument("--base", default="", help="git ref to compare with, to find deleted flow files")
    a = ap.parse_args()
    if a.cmd == "stage":
        cmd_stage(a)
    else:
        cmd_check(a, deploy=a.cmd == "deploy")


if __name__ == "__main__":
    main()
