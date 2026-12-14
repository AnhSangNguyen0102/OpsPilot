terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
    # Only used to give the Container Registry a globally unique name.
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# The subscription comes from the ARM_SUBSCRIPTION_ID environment variable
# (or the active `az login` context), so no IDs are stored in this repository.
provider "azurerm" {
  features {}
}
