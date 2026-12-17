# IDs of what is already running. They are names, not secrets: nothing can be
# read or changed with them without an API token. Override any of them with
# -var or a terraform.tfvars file (ignored by Git) if you move the project.

# ---------- Render ----------

variable "render_owner_id" {
  description = "Render workspace ID (Workspace Settings; starts with tea- or usr-)."
  type        = string
  default     = "tea-dbehkm0ae00c73d67u4g"

  validation {
    condition     = can(regex("^(tea|usr)-[a-z0-9]+$", var.render_owner_id))
    error_message = "A Render workspace ID starts with tea- (team) or usr- (personal)."
  }
}

variable "render_service_id" {
  description = "ID of the existing quickserve-api web service (in its dashboard URL; starts with srv-)."
  type        = string
  default     = "srv-dc6h6dlg1s2s73ci4340"

  validation {
    condition     = can(regex("^srv-[a-z0-9]+$", var.render_service_id))
    error_message = "A Render service ID starts with srv-."
  }
}

variable "repo_url" {
  description = "GitHub repository Render builds from."
  type        = string
  default     = "https://github.com/revant123/QuickServe"
}

variable "branch" {
  description = "Branch that deploys to the live site, on both Render and Vercel."
  type        = string
  default     = "main"
}

# ---------- Vercel ----------

variable "vercel_team_id" {
  description = "Vercel team ID (Team Settings; starts with team_)."
  type        = string
  default     = "team_Iog6rMvg7v4qWnn4Mc70V8kz"

  validation {
    condition     = startswith(var.vercel_team_id, "team_")
    error_message = "A Vercel team ID starts with team_."
  }
}

variable "vercel_project_id" {
  description = "ID of the existing quick-serve project (Project Settings; starts with prj_)."
  type        = string
  default     = "prj_PnxElPPQztZNEimjVfHeWPk8dAZt"

  validation {
    condition     = startswith(var.vercel_project_id, "prj_")
    error_message = "A Vercel project ID starts with prj_."
  }
}

variable "site_domain" {
  description = "The public address of the site."
  type        = string
  default     = "quick-serve-rho.vercel.app"
}
