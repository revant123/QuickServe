# Adopt what is already running instead of creating copies of it.
#
# An import block tells Terraform: "this resource already exists, here is its
# ID; record it in the state, then compare it with the code". The first
# `terraform plan` lists these 3 imports. Once they're in the state the blocks
# do nothing, and they stay here as a record of where each resource came from
# (and so a lost state file is rebuilt by the next plan).

import {
  to = render_web_service.api
  id = var.render_service_id
}

import {
  to = vercel_project.site
  id = "${var.vercel_team_id}/${var.vercel_project_id}"
}

import {
  to = vercel_project_domain.site
  id = "${var.vercel_team_id}/${var.vercel_project_id}/${var.site_domain}"
}
