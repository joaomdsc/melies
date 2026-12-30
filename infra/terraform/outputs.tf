output "cloud_run_url" {
  description = "HTTPS URL of the deployed Melies Cloud Run service."
  value       = google_cloud_run_v2_service.melies.uri
}

output "container_image_uri" {
  description = "Artifact Registry image URI configured for Cloud Run."
  value       = local.image_uri
}

output "runner_service_account_email" {
  description = "Least-privilege service account email attached to Cloud Run."
  value       = google_service_account.melies_runner.email
}

output "secret_ids" {
  description = "Secret Manager secret IDs to populate via `gcloud secrets versions add`."
  value       = sort(keys(google_secret_manager_secret.api_keys))
}

output "private_proxy_command" {
  description = "Command to access Melies securely when allow_unauthenticated = false."
  value       = "gcloud run services proxy ${var.service_name} --project=${var.project_id} --region=${var.region} --port=8080"
}
