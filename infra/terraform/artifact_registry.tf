resource "google_artifact_registry_repository" "melies" {
  project       = var.project_id
  location      = var.region
  repository_id = var.service_name
  description   = "Container images for the Melies Paris cinema concierge agent."
  format        = "DOCKER"
  labels        = local.common_labels

  depends_on = [google_project_service.required]
}
