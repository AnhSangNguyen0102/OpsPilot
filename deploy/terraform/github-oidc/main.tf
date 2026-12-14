# Identity that GitHub Actions uses to log in to Azure with OIDC (task 0.4).
# No client secret exists: GitHub issues a short-lived token per job, and Entra
# accepts it only when its subject matches the federated credential below.
#
# Kept separate from ../ (the VM stack) because the VM stack is destroyed after
# each test, while this identity should stay. A managed identity costs nothing.

locals {
  name = "${var.name_prefix}-ci"

  tags = merge(
    {
      project     = "opspilot"
      environment = "ci"
      managed_by  = "terraform"
    },
    var.tags,
  )

  # Subject GitHub puts in the token for a job that runs in this environment.
  github_subject = "repo:${var.github_repository}:environment:${var.github_environment}"
}

data "azurerm_subscription" "current" {}

resource "azurerm_resource_group" "ci" {
  name     = "rg-${local.name}"
  location = var.location
  tags     = local.tags
}

resource "azurerm_user_assigned_identity" "github" {
  name                = "id-${local.name}-github"
  location            = azurerm_resource_group.ci.location
  resource_group_name = azurerm_resource_group.ci.name
  tags                = local.tags
}

resource "azurerm_federated_identity_credential" "github_environment" {
  name                      = "github-${var.github_environment}"
  user_assigned_identity_id = azurerm_user_assigned_identity.github.id
  issuer                    = "https://token.actions.githubusercontent.com"
  audience                  = ["api://AzureADTokenExchange"]
  subject                   = local.github_subject
}

resource "azurerm_role_assignment" "github" {
  scope                = data.azurerm_subscription.current.id
  role_definition_name = var.role_definition_name
  principal_id         = azurerm_user_assigned_identity.github.principal_id
  principal_type       = "ServicePrincipal"
}
