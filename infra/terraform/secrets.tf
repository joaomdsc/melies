# Secret Manager shells only — populate secret versions out-of-band via `gcloud secrets versions add`
# so raw API keys never appear in source control, Terraform variables, or tfstate.

resource "google_secret_manager_secret" "api_keys" {
  for_each = local.required_secret_ids

  project   = var.project_id
  secret_id = each.value
  labels    = local.common_labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.required]
}
