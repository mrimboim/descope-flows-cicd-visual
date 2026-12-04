# Descope flows CI/CD

Promote Descope flows **Dev → Staging → Production** through reviewed pull requests,
one flow at a time. Only flows move. Connectors, their secrets, roles, styles and project
settings in each environment are never touched.

```
Dev (console)  ──[Promote: Dev → Staging]──▶  PR: flows/staging/*.json  ──merge──▶  [Deploy: Staging]     ──▶ Staging
flows/staging  ──[Promote: Staging → Production]──▶  PR: flows/production/*.json  ──merge──▶  [Deploy: Production] ──▶ Production
```

## How it works

Each flow lives in git as `flows/<env>/<flow-id>.json`, exactly as Descope's
`GET /v1/mgmt/flow` returns it. Deploying it is `POST /v1/mgmt/flow`, which maps the
flow's connectors and roles onto the target project's own, **by name**. No project
snapshots are used, so there is no project-size limit (only a per-flow one) and no
connector secrets to supply.

That endpoint never fails on something it can't map: a missing connector keeps Dev's ID,
a missing role is silently dropped, and a call to a missing subflow is accepted. So every
flow is **checked before anything is written**:

| Check | If it fails |
| --- | --- |
| every connector the flow uses exists in the target, by name | create it there with the same name |
| every role the flow assigns exists in the target, by name | create it there with the same name |
| every subflow it calls exists in the target or is in the same folder | promote the subflow too |
| a deleted flow isn't still called by another flow | keep it, or update the callers first |

The checks run on the PR (as the status **Flows check: staging / production**) and again
at the start of every deploy. If any fails, nothing is written and the run says why.

Everything is in `scripts/flows.py` (Python 3 standard library only, no Descope CLI).

## Promoting flows

1. **Actions → Promote: Dev → Staging → Run workflow**
   - **flows**: flow IDs, comma separated (`sign-up-or-in, step-up`), or `all`.
   - **Include subflows** (on by default): also copy every subflow the listed flows
     call, and the subflows those call. Turn it off to promote a parent without a subflow
     change that isn't ready. The parent then keeps calling the subflow already in Staging.
2. A PR opens. Its description lists each flow with its subflow tree, marked new,
   changed, unchanged, deleted or not included. The **Flows check: staging** status must be
   green; if it's red, open *Details* for the reason.
3. Review and merge. **Deploy: Staging** runs automatically.
4. When it's ready for Production, run **Promote: Staging → Production** with the flow IDs.
   It copies them from `flows/staging/` in git, so Production gets exactly what was reviewed
   and deployed to Staging. Review, merge, and **Deploy: Production** runs.

A Production PR only ever opens when someone runs the workflow.

### What a deploy does

- Goes through **every** flow in `flows/<env>/`, subflows before the flows that call them.
  A flow whose live copy is already identical to the file is left alone; the rest are
  imported. A flow whose earlier deploy failed is picked up again.
- Deletes the flows whose files the merged PR removed.
- Runs one at a time per environment.

### Deleting a flow

Delete it in Dev, then promote it by name (`flows: old-flow`). The PR removes
`flows/staging/old-flow.json`, and the deploy deletes the flow from Staging. Promote it to
Production the same way.

- Only flows you list by name are deleted. `all` never deletes.
- The check refuses to delete a flow that another flow still calls as a subflow.
- Deleting a parent never deletes its subflows; list them if they should go too.

### Things to know

- **Importing a flow upgrades it to the current components version**
  (`metadata.componentsVersion`), even if nothing else changed. Check a promoted flow's
  screens in Staging before promoting it to Production.
- On PRs opened by the promote workflows, GitHub may show a "Flows check" workflow run
  waiting for approval or marked failed with no jobs. That is GitHub holding the
  automatic run for bot-opened PRs; ignore it. The result that counts is the status
  **Flows check: staging / production**, which the promote workflow posts itself.
- **Console edits in Staging or Production are overwritten** by the next deploy to that
  environment. Make changes in Dev and promote them.
- **Rename a flow by its display name**, not its ID. Apps load flows by ID.
- **Roll back** by reverting the promotion commit in a PR; the deploy re-imports the
  previous version.
- Several promotion PRs can be open at once (each run gets its own branch). If two change
  the same flow, the second shows a merge conflict.

## What the PR shows

Flows are JSON in git, but people build them visually. So each promotion PR describes the
change the way the console would, under **What changed**:

- **One line per flow** at the top. Flows with no real change get one line and nothing else.
- **A Before / After table per flow**, one row per thing a person did: a step added or removed
  (with what it does and where it sits), a button rewired, a setting or condition changed
  (old value → new value), a text or style change on a screen, a step nothing leads to any more.
- **Diagrams** of each changed area in the console's layout, and a map of the whole flow when
  several areas changed. A flow that changed in more than 12 areas keeps its diagrams under
  one "Many changes" dropdown; above 25 only the table and the map are shown.
- **Screen pictures**, before and after with the target's theme, only for screens that look
  different. A change you cannot see (a validation message, a screen-reader label) is a table
  row marked "not visible on screen".

Export noise is ignored: empty settings, whitespace, renames-only and steps that only moved
on the canvas never show up as changes.

How it works: after `flows.py stage`, `tools/flow-diff/pr_section.sh` compares the staged
files with `HEAD`, writes the section into the PR description and pushes the pictures as one
commit to `refs/flow-diffs/<target>-<run id>`. That ref is not a branch: nothing lands on
`main`, normal clones do not download it, and the links keep working after the PR is merged.
The step only adds to the PR description. It does not touch `flows/`, the check or the
deploy, and if it fails the PR is opened without the section.

To turn it off for a workflow, pass `visual_diff: false` to `_promote.yml` (hydrate does).
To try it locally: `FLOW_DIFF_DRY_RUN=1 bash tools/flow-diff/pr_section.sh flows/staging /tmp/body.md`
after changing a file under `flows/staging/`. Screen pictures need `npm ci` in
`tools/flow-diff/` and Chrome; without them everything else still works.

## Starting with existing projects (hydrate)

To adopt this for projects that already have flows, run **Hydrate: pull live flows into
git** once for `staging` and once for `production` (`flows: all`, or a list of the flow IDs
you want to manage). Each run opens a PR that adds the environment's live flows to
`flows/<env>/`. Nothing in Descope changes, and merging it changes nothing either: the
deploy sees every flow already matches and leaves it alone. From then on, promote as usual.

If a live flow already calls a subflow that doesn't exist in that project, the hydrate PR
lists it under "Already broken in the source" and carries on. The check only examines flows
a deploy would actually write, so a flow that is already identical in the target never
blocks a PR.

The first promotion of a flow after hydrating shows connector and role IDs changing in the
PR diff (the file switches from the environment's own IDs to Dev's). That is expected; the
import maps them by name.

## Setup

1. **Variables** (Settings → Secrets and variables → Actions → Variables):
   `DEV_PROJECT_ID`, `STAGING_PROJECT_ID`, `PRODUCTION_PROJECT_ID`, and `DESCOPE_BASE_URL`
   only if you're not on `https://api.descope.com`.
2. **Secrets:** `MANAGEMENT_KEY` with access to all three projects, or per environment
   `DEV_MANAGEMENT_KEY`, `STAGING_MANAGEMENT_KEY`, `PRODUCTION_MANAGEMENT_KEY`.
3. **Settings → Actions → General → Workflow permissions:** read and write, and allow
   GitHub Actions to create pull requests.
4. **Branch protection on `main`:** require a PR with an approving review, and require the
   status checks **Flows check: staging** and **Flows check: production** (they appear in
   the list after the first promotion). Without this a red PR can still be merged; its
   deploy then fails without writing anything.
5. Optional: create a `production` Environment with required reviewers and set
   `environment_name: production` in `deploy-production.yml`.

Connectors and roles must have the **same names** in every environment. Create them once
per environment in the console or with Terraform; this pipeline never changes them.

## Workflows

| Workflow | What it does |
| --- | --- |
| `promote-dev-to-staging.yml` | Run manually: exports flows from Dev, opens a PR, runs the check |
| `promote-staging-to-production.yml` | Run manually: copies flows from `flows/staging/`, opens a PR, runs the check |
| `hydrate.yml` | Run manually: pulls an environment's live flows into `flows/<env>/` as a PR |
| `flows-check.yml` | Checks flows against the target and posts the "Flows check" status |
| `deploy-staging.yml` / `deploy-production.yml` | On merge: check, import, delete |
| `_promote.yml` / `_deploy.yml` | Shared steps for the above |

PRs opened by GitHub Actions don't trigger other workflows, so the promote workflows run
the check themselves and post its status on the PR. PRs people open by hand are checked by
`flows-check.yml` directly.
