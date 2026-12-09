locals {
  labels = {
    managed_by = "terraform"
    workload   = "gemini-kedb-starter"
    cost_tier  = "free-tier-guarded"
  }
}

# 1. Artifact Registry with keep-count=1 cleanup to stay under the 0.5 GB free storage limit.
resource "google_artifact_registry_repository" "app" {
  location               = var.region
  repository_id          = var.service_name
  description            = "Docker images for gemini-kedb-starter (auto-pruned for free tier)."
  format                 = "DOCKER"
  cleanup_policy_dry_run = false
  labels                 = local.labels

  cleanup_policies {
    id     = "keep-latest-one"
    action = "KEEP"

    most_recent_versions {
      keep_count = 1
    }
  }

  cleanup_policies {
    id     = "delete-old-untagged"
    action = "DELETE"

    condition {
      tag_state  = "UNTAGGED"
      older_than = "86400s"
    }
  }

  cleanup_policies {
    id     = "delete-old-any"
    action = "DELETE"

    condition {
      tag_state  = "ANY"
      older_than = "86400s"
    }
  }
}

# 2. Dedicated least-privilege Cloud Run runtime service account.
resource "google_service_account" "runtime" {
  account_id   = "${var.service_name}-sa"
  display_name = "Gemini KEDB Cloud Run Runtime SA"
}

# 3. Scale-to-zero Cloud Run v2 service with strict max_instances=1 and ephemeral SQLite.
resource "google_cloud_run_v2_service" "kedb" {
  name                = var.service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false
  labels              = local.labels

  template {
    service_account                  = google_service_account.runtime.email
    timeout                          = "15s"
    max_instance_request_concurrency = 80

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "256Mi"
        }
        cpu_idle          = true
        startup_cpu_boost = false
      }

      env {
        name  = "DATABASE_URL"
        value = "sqlite:////tmp/kedb.db"
      }

      env {
        name  = "GEMINI_MODEL"
        value = "gemini-4-hydrogen"
      }

      env {
        name  = "GEMINI_EXTRACT_MODEL"
        value = "gemini-3.5-flash-lite"
      }

      env {
        name  = "RATE_LIMIT_PER_MINUTE"
        value = "60"
      }

      startup_probe {
        http_get {
          path = "/health"
        }
      }
    }
  }
}

# 4. Optional public invoker access for portfolio demos.
resource "google_cloud_run_v2_service_iam_member" "public_demo" {
  count = var.allow_unauthenticated ? 1 : 0

  project  = google_cloud_run_v2_service.kedb.project
  location = google_cloud_run_v2_service.kedb.location
  name     = google_cloud_run_v2_service.kedb.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# 5. Optional USD 1 billing budget alert guardrail.
resource "google_billing_budget" "free_tier_guard" {
  count = var.billing_account_id != "" ? 1 : 0

  billing_account = var.billing_account_id
  display_name    = "${var.service_name} Free-Tier Guardrail"

  budget_filter {
    projects = ["projects/${var.project_id}"]
  }

  amount {
    specified_amount {
      currency_code = "USD"
      units         = tostring(var.budget_amount_usd)
    }
  }

  threshold_rules {
    threshold_percent = 0.1
  }

  threshold_rules {
    threshold_percent = 0.5
  }

  threshold_rules {
    threshold_percent = 0.9
  }

  threshold_rules {
    threshold_percent = 1.0
  }

  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }
}
