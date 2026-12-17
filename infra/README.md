# QuickServe's infrastructure

| Folder | What it is |
|---|---|
| `terraform/` | The live site as code: the API on **Render**, the React app on **Vercel**. This file. |
| `k8s/` | Kubernetes manifests (minikube on your laptop, kind in CI). See "Kubernetes (Phase 7)" in the main README. |
| `compose/` | The nginx config Docker Compose uses to put the app and the API on one origin. |

The AWS Terraform (Phases 6 and 16: VPC, RDS, one EC2 server, GitHub OIDC deploys) was removed in December 2026, when the live site settled on Render and Vercel. It's still in Git history: `git show a2b970f:infra/README.md`, and the code under `a2b970f:infra/`.

## What Terraform manages

```
infra/terraform/
├── versions.tf          Terraform and provider versions (render-oss/render, vercel/vercel)
├── providers.tf         tokens come from environment variables, never from a file
├── variables.tf         IDs of what's already running (not secrets)
├── imports.tf           adopt the 3 existing resources instead of creating copies
├── render.tf            the API: free web service, Docker, Singapore, deploys after CI passes
├── vercel.tf            the frontend project and its public address
├── outputs.tf           the two URLs, and the variable names Terraform keeps but doesn't own
├── modules/service_env/ the rule for the API's environment variables (with its own tests)
└── tests/               `terraform test` with mock providers: no account, no tokens
```

| Resource | What it is | Imported from |
|---|---|---|
| `render_web_service.api` | `quickserve-api`, free plan, Singapore, Docker, `sh scripts/render_start.sh`, `/health`, deploys a commit only after GitHub's checks pass | `srv-dc6h6dlg1s2s73ci4340` |
| `vercel_project.site` | `quick-serve`, Vite, root directory `frontend`, production branch `main` | `team_.../prj_...` |
| `vercel_project_domain.site` | `quick-serve-rho.vercel.app`, the public address | `team_.../prj_.../quick-serve-rho.vercel.app` |

All three have `prevent_destroy`: Terraform refuses any plan that would delete or replace them.

**What it deliberately does not manage:**

- **QuickKart's Postgres and Key Value.** QuickServe borrows them (its own database `quickserve`, Redis number 1), because Render's free plan allows one of each per workspace. Terraform never imports, reads or changes them: a mistake there would delete QuickKart's data. `DATABASE_URL` and `REDIS_URL` stay in the Render dashboard.
- **Secret values.** `JWT_SECRET_KEY`, `SEED_*_PASSWORD`, `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL`, `DATABASE_URL` and `REDIS_URL` are set in the dashboard and kept as they are (next section).
- **Vercel's build settings, rewrites and headers.** They're in `frontend/vercel.json`, next to the code they build, and Vercel reads them on every deploy.
- **Deploys.** Render and Vercel still deploy every merge to `main` by themselves. Terraform manages *settings*, not releases.

## How the API's environment variables work

The rule, in `modules/service_env/main.tf`:

> the variables sent to Render = what the service has now, with Terraform's settings laid on top

Terraform owns the eleven non-secret settings in `render.tf` (`ENVIRONMENT`, `DATABASE_NAME`, `REDIS_DB`, `SEED_ON_START`, `DEMO_FLEET`, the metrics ports, `TRACING_ENABLED` and the pool sizes). Everything else on the service, it reads and sends back unchanged.

Why not just leave the secrets out? Because the Render provider sends the service's **complete** list of variables on every update. Its update code calls Render's "update environment variables" endpoint with exactly what's in `env_vars` ([`internal/provider/common/client.go`, `updateEnvVars`](https://github.com/render-oss/terraform-provider-render/blob/v1.9.2/internal/provider/common/client.go)). A variable missing from the list would be deleted, so leaving the secrets out would wipe `DATABASE_URL`, `AI_API_KEY` and the passwords on the first `apply`. Reading the current list first means:

- changing a setting in `render.tf` changes it on Render;
- a setting someone changed by hand in the dashboard is put back on the next `apply` (the plan shows it first);
- a variable you add in the dashboard is kept;
- to delete a variable, delete it in the dashboard (and from `render.tf` if it's one of Terraform's).

The module refuses names that look like secrets (`SECRET`, `PASSWORD`, `API_KEY`, `TOKEN`, `..._URL`), so one can't slip into Git by accident.

## One time: hand the service over from the Blueprint

Until now `render.yaml` (a Render **Blueprint**) managed the service, with Auto Sync on: every push to `main` re-applied it. Two tools managing one service fight: on its next sync a Blueprint overwrites changes made outside it that conflict with the file. This pull request removes `render.yaml`, so the Blueprint has to stop syncing.

1. Render Dashboard → **Blueprints** → `quickserve` → **Settings** → set **Auto Sync** to **No**. If the page offers **Disconnect**, you can do that instead.
2. Neither deletes anything. Syncing never deletes an existing resource, even when its definition leaves the file or the Blueprint is disconnected; disconnecting only stops the syncing.

If you merge first, the Blueprint's next sync fails because `render.yaml` is gone. That failure changes nothing on the service, but it's noise; turn Auto Sync off and it stops.

## First run: adopt what's running

You need Terraform 1.7 or newer (CI uses 1.17.3): `brew install terraform` on a Mac.

**1. Two tokens, in environment variables only.** Never in a file in this folder.

- **Render:** Dashboard → your avatar → **Account Settings** → **API Keys** → **Create API key**, for the workspace that has `quickserve-api`. If you're offered permissions, it needs read and write on services and environment variables.
- **Vercel:** **Account Settings** → **Tokens** (https://vercel.com/account/tokens) → name it, scope it to the team that owns `quick-serve`, pick an expiry → **Create**. Vercel shows the value once.

```bash
cd ~/quickserve/infra/terraform
export RENDER_API_KEY='rnd_...'
export VERCEL_API_TOKEN='...'
```

**2. Initialise and plan.**

```bash
terraform init      # downloads the two providers, checked against .terraform.lock.hcl
terraform plan
```

The first time, the last line is:

```
Plan: 3 to import, 0 to add, 1 to change, 0 to destroy.
```

The one change must be `render_web_service.api` with nothing but this inside it:

```
      # Warning: this attribute value will be marked as sensitive and will not
      # display in UI output after applying this change. The value is unchanged.
      ~ env_vars = (sensitive value)
```

That isn't a change to Render. The imported state marks only each variable's value as secret, while the code marks the whole list, and Terraform shows the difference in markings as an update. When the values are equal and only the markings differ, Terraform writes the new markings to its state file and doesn't call the provider at all, so nothing is sent to Render and nothing redeploys. From the second plan on it says `No changes.`

**If the plan shows anything else, stop** and read "When the plan isn't clean" below: a change to any other attribute, a change to the Vercel project, or anything `to destroy` (which `prevent_destroy` makes Terraform refuse anyway).

**3. Apply.**

```bash
terraform apply     # shows the same plan, then asks: type yes
```

The imports only record the resources in the state file; nothing on Render or Vercel changes. `terraform output` then prints the two URLs and the dashboard-only variable names.

## Changing something

1. Edit `render.tf` or `vercel.tf` on a branch, open a pull request. CI checks the code (`fmt`, `validate`, `test`).
2. After merging, on your laptop: `git pull`, then `terraform plan`. Read it: it should show only the change you made.
3. `terraform apply`. For a change to the Render service, the provider starts a deploy so the new settings take effect.

The plan step is the whole point: a pull request shows *what you meant*, the plan shows *what will happen*.

## When the plan isn't clean

| The plan says | What it means | What to do |
|---|---|---|
| `~ update in-place` on a Vercel setting (for example `node_version`, `root_directory`, `vercel_authentication`) | The dashboard has a different value from `vercel.tf` | Decide which one is right. To keep the dashboard's, change `vercel.tf` to match and plan again |
| `~ update in-place` on `env_vars`, only for one of the eleven settings | Someone changed it in the dashboard | Applying puts Terraform's value back. If the dashboard's value is the right one, change it in `render.tf` |
| `~ update in-place` on `env_vars` with keys you don't recognise disappearing | Shouldn't happen (the module keeps every dashboard key) | Stop and check `terraform output dashboard_only_variables` against the dashboard |
| `Error: Instance cannot be destroyed` (`prevent_destroy`) | Something in the code would delete or replace a live resource (a renamed service, a different region) | Don't remove `prevent_destroy`. Undo the change that caused it |
| `Error: Output refers to sensitive values` (`dashboard_only_variables`) | You have the first version of this folder | `git pull`: fixed by releasing only the variable names with `nonsensitive()` |
| `- output_directory = "dist" -> null` on the Vercel project | The code is missing a dashboard override | Fixed: `vercel.tf` now sets `dist`, matching `frontend/vercel.json` |
| `401` / `403` / `Unauthorized` | A token is missing, expired or scoped to the wrong workspace or team | Check the two `export` lines |
| `Cannot import non-existent remote object` | An ID in `variables.tf` doesn't match | Copy the right one from the dashboard URL |

## The state file

The state, `terraform.tfstate`, is Terraform's record of which real resource each block in the code is. It's a local file in this folder, ignored by Git (`.gitignore`), and it **contains the service's environment variables in plain text**: the provider reads every variable to compare it, secrets included, and Terraform stores all resource attributes in the state. Treat it like a password file: don't commit it, don't paste it, don't sync it to a shared drive.

If you lose it, nothing breaks. The import blocks stay in `imports.tf`, so the next `terraform plan` simply adopts the same three resources again.

A team would keep the state in a remote backend (HCP Terraform, or an S3 bucket as the AWS setup did) so two people never apply from different copies. For one person and three resources, a local file is the honest choice.

## Tests

```bash
cd infra/terraform
terraform init -backend=false && terraform test     # 7 checks, mock Render and Vercel
cd modules/service_env
terraform init -backend=false && terraform test     # 5 checks of the variable rule, real values
```

- The root tests use **mock providers**, which invent IDs instead of calling Render or Vercel. Mocks can't import, so `override_resource` stands in for the three adopted resources. They check the free plan and region, deploy-after-CI, the start script and health check, previews off, the Vercel root directory and branch, that `frontend/vercel.json` forwards `/api` to this service, and that a malformed ID is rejected before any API call.
- The mocks return an empty map for the data source's nested `env_vars`, so the variable rule is tested in its own module with real values: dashboard variables are kept unchanged, Terraform's settings win, an empty service gets just the settings, and a secret or a URL with a password in `settings` is refused.

CI's `terraform` job runs `fmt -check`, `validate` and both test suites on every pull request, and checks that the lock file covers Linux, Mac and Windows.

## Stopping using Terraform

To hand a resource back to the dashboard **without deleting it**, replace its `resource` block with a `removed` block (Terraform 1.7+), then `terraform apply`:

```hcl
removed {
  from = render_web_service.api
  lifecycle {
    destroy = false
  }
}
```

Deleting a `resource` block without this would plan a destroy. `prevent_destroy` only protects a resource whose block is still in the code.
