variable "location" {
  description = "Azure region. Azure for Students only allows some regions; record the one that works in README.md."
  type        = string
}

variable "name_prefix" {
  description = "Prefix for every resource name."
  type        = string
  default     = "opspilot"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,14}$", var.name_prefix))
    error_message = "name_prefix must be 2-15 chars: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "environment" {
  description = "Environment label used in names and tags."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z0-9]{2,8}$", var.environment))
    error_message = "environment must be 2-8 lowercase letters or digits."
  }
}

variable "tags" {
  description = "Extra tags merged over the default ones (project, environment, managed_by)."
  type        = map(string)
  default     = {}
}

variable "vm_size" {
  description = "VM size. B2s_v2 = 2 vCPU, 8 GB, enough for k3s plus the observability stack. Check `az vm list-skus` if apply fails."
  type        = string
  default     = "Standard_B2s_v2"
}

variable "os_disk_type" {
  description = "Managed disk type for the OS disk."
  type        = string
  default     = "StandardSSD_LRS"

  validation {
    condition     = contains(["Standard_LRS", "StandardSSD_LRS", "Premium_LRS"], var.os_disk_type)
    error_message = "os_disk_type must be Standard_LRS, StandardSSD_LRS or Premium_LRS."
  }
}

variable "os_disk_size_gb" {
  description = "OS disk size in GB."
  type        = number
  default     = 30
}

variable "admin_username" {
  description = "Linux admin user on the VM."
  type        = string
  default     = "azureuser"
}

variable "ssh_public_key" {
  description = "SSH public key (contents, not a path). Password login is disabled."
  type        = string

  validation {
    condition     = can(regex("^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]+) ", var.ssh_public_key))
    error_message = "ssh_public_key must be an OpenSSH public key (ssh-ed25519, ssh-rsa or ecdsa)."
  }
}

variable "allowed_ssh_cidrs" {
  description = "CIDRs allowed to reach SSH (port 22), e.g. [\"203.0.113.7/32\"]. Opening SSH to the whole internet is refused."
  type        = list(string)

  validation {
    condition     = length(var.allowed_ssh_cidrs) > 0
    error_message = "allowed_ssh_cidrs must contain at least one CIDR."
  }

  validation {
    condition = alltrue([
      for cidr in var.allowed_ssh_cidrs :
      can(cidrhost(cidr, 0)) && !contains(["0.0.0.0/0", "::/0"], cidr)
    ])
    error_message = "Each entry must be a valid CIDR, and 0.0.0.0/0 or ::/0 is not allowed."
  }
}

variable "acr_sku" {
  description = "Container Registry SKU."
  type        = string
  default     = "Basic"

  validation {
    condition     = contains(["Basic", "Standard", "Premium"], var.acr_sku)
    error_message = "acr_sku must be Basic, Standard or Premium."
  }
}
