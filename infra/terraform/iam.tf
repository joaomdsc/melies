resource "google_service_account" "melies_runner" {
  project      = var.project_id
  account_id   = "${var.service_name}-runner"
  display_name = "Melies Cloud Run Least-Privilege Runtime SA"

  depends_on = [google_project_service.required]
}

locals {
  runner_project_roles = toset([
    "roles/datastore.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
  ])
}

resource "google_project_iam_member" "runner_roles" {
  for_each = local.runner_project_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.melies_runner.email}"
}

# Scoped per-secret access rather than broad project-wide secretAccessor
resource "google_secret_manager_secret_iam_member" "runner_secret_access" {
  for_each = google_secret_manager_secret.api_keys

  project   = var.project_id
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.melies_runner.email}"
}
