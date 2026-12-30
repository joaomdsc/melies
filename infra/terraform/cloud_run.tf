resource "google_cloud_run_v2_service" "melies" {
  project  = var.project_id
  name     = var.service_name
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"
  labels   = local.common_labels

  template {
    service_account = google_service_account.melies_runner.email

    scaling {
      min_instance_count = 0
      max_instance_count = var.max_instance_count
    }

    containers {
      image = local.image_uri

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
        cpu_idle = true
      }

      env {
        name  = "MELIES_ENV"
        value = "production"
      }
      env {
        name  = "MELIES_GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "MELIES_DATA_MODE"
        value = var.data_mode
      }
      env {
        name  = "MELIES_STORAGE_BACKEND"
        value = "firestore"
      }
      env {
        name  = "MELIES_SECRET_BACKEND"
        value = "env"
      }
      env {
        name  = "MELIES_OTEL_EXPORTER"
        value = "cloud_trace"
      }
      env {
        name  = "MELIES_RATE_LIMIT_RPM"
        value = tostring(var.rate_limit_rpm)
      }
      env {
        name  = "MELIES_MODEL_PRO"
        value = var.model_pro
      }
      env {
        name  = "MELIES_MODEL_FLASH"
        value = var.model_flash
      }
      env {
        name  = "MELIES_MODEL_LITE"
        value = var.model_lite
      }

      # Secure Secret Manager runtime injection (no hardcoded credentials)
      env {
        name = "GEMINI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.api_keys["melies-gemini-api-key"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "TMDB_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.api_keys["melies-tmdb-api-key"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "GOOGLE_MAPS_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.api_keys["melies-google-maps-api-key"].secret_id
            version = "latest"
          }
        }
      }

      dynamic "env" {
        for_each = var.enable_maps_js_key ? [1] : []
        content {
          name = "GOOGLE_MAPS_JS_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.api_keys["melies-google-maps-js-api-key"].secret_id
              version = "latest"
            }
          }
        }
      }

      startup_probe {
        http_get {
          path = "/readyz"
          port = 8080
        }
        initial_delay_seconds = 5
        period_seconds        = 10
        failure_threshold     = 5
      }

      liveness_probe {
        http_get {
          path = "/healthz"
          port = 8080
        }
        period_seconds    = 30
        failure_threshold = 3
      }
    }
  }

  depends_on = [
    google_project_service.required,
    google_firestore_database.default,
    google_secret_manager_secret_iam_member.runner_secret_access,
  ]
}

# Defaults to private IAM access (allow_unauthenticated = false).
# Set allow_unauthenticated = true only when intentionally running a public demo.
resource "google_cloud_run_v2_service_iam_member" "public_invoker" {
  count = var.allow_unauthenticated ? 1 : 0

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.melies.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
