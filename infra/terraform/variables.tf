variable "project_id" {
  description = "GCP Project ID where Cloud Run and Artifact Registry are deployed."
  type        = string
}

variable "region" {
  description = "Cloud Run region. Default us-central1 preserves Tier 1 Always Free pricing and 1 GB free North America egress."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service and Artifact Registry identifier."
  type        = string
  default     = "gemini-kedb-starter"
}

variable "container_image" {
  description = "Container image URI stored in Artifact Registry."
  type        = string
}

variable "allow_unauthenticated" {
  description = "Allow public demo traffic to the Cloud Run service."
  type        = bool
  default     = true
}

variable "billing_account_id" {
  description = "Optional GCP Billing Account ID to attach a USD monthly budget alert."
  type        = string
  default     = ""
}

variable "budget_amount_usd" {
  description = "Monthly spending threshold in USD for free-tier safety notifications."
  type        = number
  default     = 1
}
