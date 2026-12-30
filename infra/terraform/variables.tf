variable "project_id" {
  description = "Google Cloud project ID hosting Melies."
  type        = string
}

variable "region" {
  description = "Google Cloud region for Artifact Registry and Cloud Run (defaults to Paris: europe-west9)."
  type        = string
  default     = "europe-west9"
}

variable "firestore_location" {
  description = "Firestore Native Mode database location (multi-region eur3 recommended for Europe)."
  type        = string
  default     = "eur3"
}

variable "service_name" {
  description = "Cloud Run service name and resource prefix."
  type        = string
  default     = "melies"
}

variable "image_tag" {
  description = "Container image tag deployed to Cloud Run."
  type        = string
  default     = "latest"
}

variable "allow_unauthenticated" {
  description = "If false (default), Cloud Run requires IAM auth (access via `gcloud run services proxy`). Flip to true for public demo mode protected by rate limits and token budgets."
  type        = bool
  default     = false
}

variable "max_instance_count" {
  description = "Maximum Cloud Run container instances for cost containment."
  type        = number
  default     = 3
}

variable "rate_limit_rpm" {
  description = "Per-IP requests-per-minute limit enforced by FastAPI."
  type        = number
  default     = 20
}

variable "data_mode" {
  description = "Runtime data mode: hybrid | live | fixture."
  type        = string
  default     = "hybrid"

  validation {
    condition     = contains(["hybrid", "live", "fixture"], var.data_mode)
    error_message = "data_mode must be one of: hybrid, live, fixture."
  }
}

variable "model_pro" {
  description = "Gemini Pro tier model ID for root coordinator and itinerary synthesizer."
  type        = string
  default     = "gemini-pro-latest"
}

variable "model_flash" {
  description = "Gemini Flash tier model ID for specialist agents."
  type        = string
  default     = "gemini-flash-latest"
}

variable "model_lite" {
  description = "Gemini Flash-Lite tier model ID for compaction, memory consolidation, and grounding critic."
  type        = string
  default     = "gemini-flash-lite-latest"
}

variable "enable_maps_js_key" {
  description = "Mount optional browser-restricted GOOGLE_MAPS_JS_API_KEY from Secret Manager; when false, Web UI uses Leaflet + OpenStreetMap."
  type        = bool
  default     = false
}
