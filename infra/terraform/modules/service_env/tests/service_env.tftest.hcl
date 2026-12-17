# The merge rule with real values: no provider, no mock, nothing to create.

variables {
  # What the dashboard holds today.
  current = {
    DATABASE_URL   = "postgres://u:p@dpg-x/quickkart_db"
    AI_API_KEY     = "dashboard-ai-key"
    JWT_SECRET_KEY = "generated-by-render"
    DEMO_FLEET     = "false" # changed by hand
  }
  settings = {
    DEMO_FLEET    = "true"
    DATABASE_NAME = "quickserve"
  }
}

run "dashboard_variables_are_kept_unchanged" {
  command = plan

  assert {
    condition = (
      output.env_vars["DATABASE_URL"].value == "postgres://u:p@dpg-x/quickkart_db" &&
      output.env_vars["AI_API_KEY"].value == "dashboard-ai-key" &&
      output.env_vars["JWT_SECRET_KEY"].value == "generated-by-render"
    )
    error_message = "A variable set in the dashboard was dropped or changed: the update would delete it."
  }

  assert {
    condition     = output.kept_names == sort(["AI_API_KEY", "DATABASE_URL", "JWT_SECRET_KEY"])
    error_message = "kept_names should list the dashboard's own variables, sorted."
  }
}

run "terraform_settings_win_and_new_ones_are_added" {
  command = plan

  assert {
    condition     = output.env_vars["DEMO_FLEET"].value == "true"
    error_message = "A setting changed by hand should be put back to Terraform's value."
  }

  assert {
    condition     = output.env_vars["DATABASE_NAME"].value == "quickserve" && length(output.env_vars) == 5
    error_message = "A new setting should be added and nothing else should appear."
  }
}

run "an_empty_service_gets_just_the_settings" {
  command = plan

  variables {
    current = {}
  }

  assert {
    condition     = sort(keys(output.env_vars)) == sort(["DATABASE_NAME", "DEMO_FLEET"]) && length(output.kept_names) == 0
    error_message = "With nothing in the dashboard, only Terraform's settings should be sent."
  }
}

run "a_secret_in_git_is_refused" {
  command = plan

  variables {
    settings = { AI_API_KEY = "sk-oops" }
  }

  expect_failures = [var.settings]
}

run "a_url_with_a_password_in_git_is_refused" {
  command = plan

  variables {
    settings = { DATABASE_URL = "postgres://u:p@h/db" }
  }

  expect_failures = [var.settings]
}
