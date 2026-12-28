# The API on Render's free plan: one Docker web service that runs the API, the
# worker and the notifier together (scripts/render_start.sh explains why).
#
# Datastores are NOT here on purpose. Render's free plan allows one free
# Postgres and one free Key Value per workspace, and QuickKart owns both
# (quickkart-db, quickkart-redis). QuickServe borrows them: its own database,
# "quickserve", on that Postgres server, and Redis database number 1.
# Terraform must never manage or import them: a mistake here would delete
# QuickKart's data. The connection strings stay in the Render dashboard.

locals {
  # Settings Terraform owns. Change one here, run `terraform apply`, and
  # Render redeploys with it. Never put a secret in this map: it's in Git.
  api_settings = {
    ENVIRONMENT = "production" # not local/test/ci, so the seed refuses the public demo passwords

    # Our own database and Redis number on QuickKart's servers.
    DATABASE_NAME = "quickserve"
    REDIS_DB      = "1" # QuickKart uses 0

    SEED_ON_START = "true" # load the demo restaurants once; skips what exists
    DEMO_FLEET    = "true" # simulated riders, so delivery slots are available

    # Only the API's port is reachable on Render, and Jaeger isn't deployed.
    METRICS_PORT          = "0"
    WORKER_METRICS_PORT   = "0"
    NOTIFIER_METRICS_PORT = "0"
    TRACING_ENABLED       = "false"

    # Print each request's SQL in the service's Logs, without values: all, slow or off.
    QUERY_LOG = "all"

    # 512 MB of memory holds three Python processes: keep their pools small.
    DB_POOL_SIZE    = "3"
    DB_MAX_OVERFLOW = "5"
  }
}

# Everything else on the service is set in the Render dashboard, and Terraform
# keeps it exactly as it finds it: DATABASE_URL and REDIS_URL (QuickKart's
# servers), JWT_SECRET_KEY, SEED_CUSTOMER_PASSWORD, SEED_STAFF_PASSWORD,
# AI_API_KEY, AI_BASE_URL, AI_MODEL, and anything you add later. Why that
# needs code at all is explained in modules/service_env/main.tf.
module "api_env" {
  source = "./modules/service_env"

  current  = { for name, env in coalesce(data.render_web_service.current.env_vars, {}) : name => env.value }
  settings = local.api_settings
}

# The service as it is right now, read (never changed) on every plan.
data "render_web_service" "current" {
  id = var.render_service_id
}

resource "render_web_service" "api" {
  name   = "quickserve-api"
  plan   = "free"
  region = "singapore" # the closest Render region to India

  runtime_source = {
    docker = {
      repo_url        = var.repo_url
      branch          = var.branch
      dockerfile_path = "./Dockerfile"
      context         = "."

      # Deploy a commit to main only after GitHub's checks (CI) pass on it.
      auto_deploy         = true
      auto_deploy_trigger = "checksPass"
    }
  }

  # Migrations, the seed, the worker, the notifier, then the API. Free web
  # services can't use a pre-deploy command, so migrations run here.
  start_command     = "sh scripts/render_start.sh"
  health_check_path = "/health"

  previews = {
    generation = "off" # a preview would share QuickKart's database: keep them off
  }

  env_vars = module.api_env.env_vars

  lifecycle {
    # Destroying this would delete the live API and its URL. Terraform refuses
    # any plan that would destroy or replace it.
    prevent_destroy = true
  }
}
