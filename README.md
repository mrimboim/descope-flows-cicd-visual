# Descope flows CI/CD

Move Descope flows **Dev → Staging → Production** through pull requests you review.
Each PR shows what changed in the flow as a table, diagrams and screen pictures.

Only flows move. Connectors, secrets, roles, styles and project settings are never touched.

```
Dev (console) ──[Promote: Dev → Staging]────────▶ PR ──merge──▶ Staging
flows/staging ──[Promote: Staging → Production]──▶ PR ──merge──▶ Production
```

## 1. Set up (once)

1. **Create your repo** from this one: **Use this template → Create a new repository**.
2. **Add variables** (Settings → Secrets and variables → Actions → Variables):

   | Variable | Value |
   | --- | --- |
   | `DEV_PROJECT_ID` | your Dev project ID |
   | `STAGING_PROJECT_ID` | your Staging project ID |
   | `PRODUCTION_PROJECT_ID` | your Production project ID |
   | `DESCOPE_BASE_URL` | only if you are not on `https://api.descope.com` |

3. **Add a secret** (same page → Secrets): `MANAGEMENT_KEY`, a management key with access
   to all three projects. To use a separate key per project, add `DEV_MANAGEMENT_KEY`,
   `STAGING_MANAGEMENT_KEY` and `PRODUCTION_MANAGEMENT_KEY` instead.
4. **Let Actions open PRs** (Settings → Actions → General → Workflow permissions):
   choose **Read and write permissions** and tick **Allow GitHub Actions to create and
   approve pull requests**.
5. **Give connectors and roles the same names in every project.** Flows are matched to
   them by name. Create them in the console or with Terraform; this pipeline never changes
   them.

Recommended once the first PR has run: protect `main` (require a PR with an approving
review, and require the checks **Flows check: staging** and **Flows check: production**).

## 2. Pick your starting point

**Staging or Production already has flows → hydrate first.**
Run **Actions → Hydrate: pull live flows into git** once with `staging` and once with
`production`. Each run opens a PR that copies that project's live flows into
`flows/<env>/`. Merge each PR soon after it opens. Nothing in Descope changes: the deploy
sees every flow already matches and leaves it alone. Then promote as in step 3.

**Staging and Production are new or empty → skip hydrate.** Go straight to step 3.

## 3. Promote flows

1. **Actions → Promote: Dev → Staging → Run workflow.**
   - **flows**: flow IDs separated by commas (`sign-up-or-in, step-up`), or `all`.
   - **Include subflows** (on by default): also brings every subflow those flows call.
2. **Review the PR.** It lists each flow and shows what changed. The **Flows check: staging**
   status must be green; if it is red, open *Details* for the reason.
3. **Merge.** **Deploy: Staging** runs on its own and imports the flows.
4. **When ready for Production**, run **Promote: Staging → Production** with the same flow
   IDs. It copies them from `flows/staging/` in git, so Production gets exactly what was
   reviewed and deployed to Staging. Review, merge, and **Deploy: Production** runs.

## What the PR shows

- **One line per flow** at the top.
- **A Before / After table**: one row per change, such as a step added or removed, a button
  that now leads somewhere else, a setting or condition changed, or a screen text changed.
- **Diagrams** of each changed area, laid out as in the console.
- **Screen pictures**, before and after, for screens that look different.

Changes that are only export noise (empty settings, a step moved on the canvas) are left out.
If this part ever fails, the PR still opens without it. It never affects the check or the deploy.

## What is checked before anything is written

The check runs on the PR and again at the start of every deploy. If it fails, nothing is
written and the run says why.

| The check needs | If it fails |
| --- | --- |
| every connector and role the flow uses to exist in the target, by name | create it there with the same name |
| every subflow the flow calls to be in the target or in `flows/<env>/` | promote the subflow too |
| a deleted flow not to be called by another flow | keep it, or update the callers first |

## Good to know

- **Edit flows in Dev only.** Console edits made in Staging or Production are overwritten by
  the next deploy to that project.
- **Delete a flow** by deleting it in Dev, then promoting it by name (`flows: old-flow`).
  `all` never deletes.
- **Roll back** by reverting the promotion commit in a PR. The deploy puts the previous
  version back.
- **Rename a flow by its display name, not its ID.** Apps load flows by ID.
- **Importing a flow upgrades it to the current components version.** Look at its screens in
  Staging before promoting to Production.
- **A "Flows check" run may show as waiting or failed with no jobs** on PRs the pipeline
  opens. Ignore it. The result that counts is the status **Flows check: staging / production**.
- **The GitHub actions used are pinned to commit SHAs** (`actions/checkout` and
  `actions/setup-node`, v4.4.0), so the pipeline passes in organizations that require it.
- **A missing project ID variable stops the run** with a message naming the variable.
- **Optional approval gate for Production:** create a `production` Environment with required
  reviewers and set `environment_name: production` in `deploy-production.yml`.

## Workflows

| Workflow | When it runs | What it does |
| --- | --- | --- |
| Promote: Dev → Staging | you run it | exports flows from Dev and opens a PR |
| Promote: Staging → Production | you run it | copies flows from `flows/staging/` and opens a PR |
| Hydrate: pull live flows into git | you run it, once per project | copies a project's live flows into git as a PR |
| Flows check | on every flow PR | checks the flows against the target project |
| Deploy: Staging / Deploy: Production | on merge | checks, imports changed flows, deletes removed ones |

The logic is in `scripts/flows.py` (Python 3, no extra packages). The PR section is built by
`tools/flow-diff/`. To switch it off, pass `visual_diff: false` to `_promote.yml`.
