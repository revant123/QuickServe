# QuickServe's live hosting, as code: the API on Render, the React app on Vercel.
#
# This stack ADOPTS what is already running (see imports.tf). It never creates
# a second service, and it never touches QuickKart's database or Key Value,
# which QuickServe only borrows.
#
#   export RENDER_API_KEY=...      # Render: Account Settings -> API Keys
#   export VERCEL_API_TOKEN=...    # Vercel: Account Settings -> Tokens
#   terraform init
#   terraform plan                 # first time: 3 to import, 1 to change (env_vars only), 0 to destroy
#   terraform apply
#
# Step by step, and what to do if the plan says anything else: infra/README.md.

terraform {
  # 1.5 added import blocks, 1.7 mock providers for `terraform test`.
  required_version = ">= 1.7.0"

  required_providers {
    render = {
      source  = "render-oss/render"
      version = "~> 1.9"
    }
    vercel = {
      source  = "vercel/vercel"
      version = "~> 5.33"
    }
  }

  # No backend block: the state is a local file, terraform.tfstate, next to
  # this one and ignored by Git. It holds the service's environment variables
  # in plain text (the provider reads them all), so treat it like a password
  # file. Lose it and nothing breaks: the import blocks adopt the same
  # resources again on the next plan.
}
