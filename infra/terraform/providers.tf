# Credentials never go in a file. Each provider reads its token from an
# environment variable: RENDER_API_KEY and VERCEL_API_TOKEN.

provider "render" {
  owner_id = var.render_owner_id
  # After Terraform changes a service setting, the provider starts a deploy
  # so the change takes effect (skip_deploy_after_service_update = false).
}

provider "vercel" {
  team = var.vercel_team_id
}
