locals {
  image_uri = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.melies.repository_id}/${var.service_name}:${var.image_tag}"

  common_labels = {
    app        = var.service_name
    managed_by = "terraform"
    component  = "paris-cinema-concierge"
  }

  required_secret_ids = toset([
    "melies-gemini-api-key",
    "melies-tmdb-api-key",
    "melies-google-maps-api-key",
    "melies-google-maps-js-api-key",
  ])
}
