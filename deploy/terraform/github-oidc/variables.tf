variable "location" {
  description = "Azure region for the identity's resource group (must be allowed by the subscription policy)."
  type        = string
  default     = "koreacentral"
}

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
  default     = "opspilot"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,14}$", var.name_prefix))
    error_message = "name_prefix must be 2-15 chars: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "github_repository" {
  description = "GitHub repository allowed to log in, as owner/name."
  type        = string
  default     = "AnhSangNguyen0102/OpsPilot"

  validation {
    condition     = can(regex("^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$", var.github_repository))
    error_message = "github_repository must look like owner/name."
  }
}

variable "github_owner_id" {
  description = "Numeric ID of the repository owner. GitHub puts it in the OIDC subject (repo:<owner>@<owner_id>/<repo>@<repo_id>:...). Find it with: curl https://api.github.com/repos/<owner>/<repo>. Set to null for the legacy name-only subject."
  type        = number
  default     = 275095696
  nullable    = true
}

variable "github_repository_id" {
  description = "Numeric ID of the repository, used with github_owner_id in the OIDC subject. Set to null for the legacy name-only subject."
  type        = number
  default     = 1495740516
  nullable    = true

  validation {
    condition     = (var.github_repository_id == null) == (var.github_owner_id == null)
    error_message = "Set both github_owner_id and github_repository_id, or neither."
  }
}

variable "github_environment" {
  description = "GitHub Actions environment whose jobs may log in. Only jobs that declare this environment get a matching token subject."
  type        = string
  default     = "azure-dev"

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]{1,255}$", var.github_environment))
    error_message = "github_environment must be a plain environment name."
  }
}

variable "role_definition_name" {
  description = "Azure role given to the CI identity on the subscription. Reader is enough to verify the login (task 0.4)."
  type        = string
  default     = "Reader"

  validation {
    condition     = !contains(["Owner", "User Access Administrator", "Role Based Access Control Administrator"], var.role_definition_name)
    error_message = "The CI identity must not get a role that can grant permissions."
  }
}

variable "tags" {
  description = "Extra tags merged over the default ones."
  type        = map(string)
  default     = {}
}
