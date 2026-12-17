# The rule for a Render service's environment variables, in one place so it
# can be tested on its own:
#
#   result = what the service has now, with Terraform's settings laid on top
#
# The Render provider replaces a service's WHOLE list of variables on every
# update. If Terraform only sent its own settings, every variable set in the
# dashboard (database URL, API keys, passwords) would be deleted. Starting
# from the current list means Terraform can add and change its own settings
# but never removes one of yours. To delete a variable, delete it in the
# dashboard (and from `settings`, if it's there).

terraform {
  required_version = ">= 1.7.0"
}

variable "current" {
  description = "The service's variables right now, name => value (from the render_web_service data source)."
  type        = map(string)
  default     = {}
  nullable    = false
  sensitive   = true # secrets are in here; Terraform hides them in every plan and output
}

variable "settings" {
  description = "Variables Terraform owns, name => value. Committed to Git, so never a secret."
  type        = map(string)

  validation {
    # A guard, not a guarantee: catches the obvious names.
    condition     = length([for name in keys(var.settings) : name if can(regex("(?i)(SECRET|PASSWORD|API_KEY|TOKEN|_URL$)", name))]) == 0
    error_message = "That looks like a secret (or a URL with a password in it). Set it in the Render dashboard, not in Git."
  }
}

output "env_vars" {
  description = "Ready for render_web_service.env_vars."
  value       = { for name, value in merge(var.current, var.settings) : name => { value = value } }
  sensitive   = true
}

output "kept_names" {
  description = "Names Terraform keeps from the dashboard without owning them."
  # The names aren't secret, only the values: nonsensitive() releases the
  # names, and the values never leave the module except into env_vars.
  value = sort(setsubtract(nonsensitive(keys(var.current)), keys(var.settings)))
}
