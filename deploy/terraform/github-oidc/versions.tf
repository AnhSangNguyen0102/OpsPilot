terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }
}

# The subscription comes from ARM_SUBSCRIPTION_ID (or the active `az login`),
# so no IDs are stored in this repository.
provider "azurerm" {
  features {}
}
