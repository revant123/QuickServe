# The React app on Vercel. Vercel builds frontend/ on every push and serves it
# from its CDN. Requests to /api/*, /docs and /health are forwarded to the
# Render service by the rewrites in frontend/vercel.json, so the browser only
# ever talks to one origin.
#
# Build settings (install and build commands, output folder, rewrites and
# security headers) live in frontend/vercel.json, next to the code they
# build. This file only holds what vercel.json can't: which repository and
# folder the project builds, and who may open preview deployments.

resource "vercel_project" "site" {
  name      = "quick-serve"
  framework = "vite"

  # vercel.json, package.json and the app are in frontend/, not the repo root.
  root_directory = "frontend"
  node_version   = "26.x"

  # The dashboard has this override too. frontend/vercel.json says the same
  # ("outputDirectory": "dist"), and a test checks the two agree.
  output_directory = "dist"

  git_repository = {
    type              = "github"
    repo              = "revant123/QuickServe"
    production_branch = var.branch
  }

  # Previews (one per pull request) need a Vercel login with access to the
  # team. The production address stays public. "standard_protection_new" is
  # Vercel's Standard Protection: everything except production domains.
  vercel_authentication = {
    deployment_type = "standard_protection_new"
  }

  lifecycle {
    # Destroying the project deletes every deployment and the public address.
    prevent_destroy = true
  }
}

# The public address. Vercel gave it to the project when it was created.
resource "vercel_project_domain" "site" {
  project_id = vercel_project.site.id
  domain     = var.site_domain

  lifecycle {
    prevent_destroy = true
  }
}
