# `terraform test` with mock providers: no Render or Vercel account, no
# tokens, nothing created. The mocks invent IDs and URLs.

# Terraform's mocks return an empty env_vars map for the data source (they
# don't fill nested attributes), so the dashboard side of the merge is tested
# in modules/service_env/tests with real values instead.
mock_provider "render" {}
mock_provider "vercel" {}

# Mocks can't import, so these stand in for the three resources imports.tf
# adopts. The plan then compares them with the code, as it would for real.
override_resource {
  target = render_web_service.api
  values = { url = "https://quickserve-api-h4n9.onrender.com" }
}

override_resource {
  target = vercel_project.site
}

override_resource {
  target = vercel_project_domain.site
}

run "render_stays_on_the_free_plan_near_india" {
  command = plan

  assert {
    condition     = render_web_service.api.name == "quickserve-api" && render_web_service.api.plan == "free"
    error_message = "The API must stay the free quickserve-api service."
  }

  assert {
    condition     = render_web_service.api.region == "singapore"
    error_message = "Singapore is the closest Render region to India."
  }
}

run "render_deploys_only_commits_whose_checks_passed" {
  command = plan

  assert {
    condition     = render_web_service.api.runtime_source.docker.auto_deploy_trigger == "checksPass"
    error_message = "Render must wait for GitHub's checks before deploying a commit."
  }

  assert {
    condition     = render_web_service.api.runtime_source.docker.branch == "main"
    error_message = "Only main deploys to the live site."
  }

  assert {
    condition     = render_web_service.api.start_command == "sh scripts/render_start.sh"
    error_message = "The start script runs migrations, the worker and the notifier before the API."
  }

  assert {
    condition     = render_web_service.api.health_check_path == "/health"
    error_message = "Render needs /health for zero-downtime deploys."
  }

  assert {
    condition     = render_web_service.api.previews.generation == "off"
    error_message = "A preview service would share QuickKart's database."
  }
}

run "the_service_gets_terraforms_settings" {
  command = plan

  assert {
    condition     = render_web_service.api.env_vars["DEMO_FLEET"].value == "true" && render_web_service.api.env_vars["SEED_ON_START"].value == "true"
    error_message = "The demo site needs its simulated riders and seed data."
  }

  assert {
    condition     = render_web_service.api.env_vars["DATABASE_NAME"].value == "quickserve" && render_web_service.api.env_vars["REDIS_DB"].value == "1"
    error_message = "QuickServe uses its own database and Redis number on QuickKart's servers."
  }

  assert {
    condition     = !contains(["local", "test", "ci"], render_web_service.api.env_vars["ENVIRONMENT"].value)
    error_message = "With ENVIRONMENT=local/test/ci the seed would accept the public demo passwords."
  }
}

run "no_secret_is_written_in_git" {
  command = plan

  assert {
    condition = length(setintersection(
      keys(local.api_settings),
      ["DATABASE_URL", "REDIS_URL", "JWT_SECRET_KEY", "SEED_CUSTOMER_PASSWORD", "SEED_STAFF_PASSWORD", "AI_API_KEY"],
    )) == 0
    error_message = "A secret is in api_settings, which is committed to Git."
  }
}

run "vercel_builds_the_frontend_folder_from_main" {
  command = plan

  assert {
    condition     = vercel_project.site.root_directory == "frontend" && vercel_project.site.framework == "vite"
    error_message = "vercel.json and package.json are in frontend/."
  }

  assert {
    condition     = vercel_project.site.git_repository.repo == "revant123/QuickServe" && vercel_project.site.git_repository.production_branch == "main"
    error_message = "Production deploys come from main of revant123/QuickServe."
  }

  assert {
    condition     = vercel_project.site.output_directory == jsondecode(file("../../frontend/vercel.json")).outputDirectory
    error_message = "vercel.tf and frontend/vercel.json disagree on the output directory."
  }

  assert {
    condition     = vercel_project.site.vercel_authentication.deployment_type == "standard_protection_new"
    error_message = "Previews stay behind a Vercel login; production stays public."
  }

  assert {
    condition     = vercel_project_domain.site.domain == "quick-serve-rho.vercel.app"
    error_message = "The public address changed."
  }
}

run "the_api_address_in_vercel_json_is_this_service" {
  command = plan

  assert {
    condition = alltrue([
      for rewrite in jsondecode(file("../../frontend/vercel.json")).rewrites :
      startswith(rewrite.destination, "https://${render_web_service.api.name}-") if startswith(rewrite.destination, "https://")
    ])
    error_message = "frontend/vercel.json forwards /api to a different Render service."
  }
}

run "a_wrong_id_is_caught_before_any_api_call" {
  command = plan

  variables {
    render_service_id = "quickserve-api"
  }

  expect_failures = [var.render_service_id]
}
