output "site_url" {
  description = "The live site (Vercel)."
  value       = "https://${vercel_project_domain.site.domain}"
}

output "api_url" {
  description = "The API (Render). Its /health shows which commit is running."
  value       = render_web_service.api.url
}

output "dashboard_only_variables" {
  description = "Variables on the Render service that Terraform keeps but doesn't own (names only, never values)."
  value       = module.api_env.kept_names
}
