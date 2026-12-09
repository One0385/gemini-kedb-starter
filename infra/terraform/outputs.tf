output "service_url" {
  description = "Live HTTPS URL of the Cloud Run KEDB portal."
  value       = google_cloud_run_v2_service.kedb.uri
}

output "artifact_registry_url" {
  description = "Artifact Registry repository path for container pushes."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.app.repository_id}"
}

output "runtime_service_account" {
  description = "Least-privilege Cloud Run runtime service account email."
  value       = google_service_account.runtime.email
}
