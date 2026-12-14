# Offline tests: mock provider, so no Azure credentials or resources are used.

mock_provider "azurerm" {
  mock_data "azurerm_subscription" {
    defaults = {
      id              = "/subscriptions/00000000-0000-0000-0000-000000000000"
      subscription_id = "00000000-0000-0000-0000-000000000000"
    }
  }

  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-opspilot-ci/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-opspilot-ci-github"
      principal_id = "11111111-1111-1111-1111-111111111111"
      client_id    = "22222222-2222-2222-2222-222222222222"
      tenant_id    = "33333333-3333-3333-3333-333333333333"
    }
  }
}

run "trusts_only_the_github_environment" {
  command = apply

  assert {
    condition     = azurerm_federated_identity_credential.github_environment.subject == "repo:AnhSangNguyen0102@275095696/OpsPilot@1495740516:environment:azure-dev"
    error_message = "Subject must pin the repository (with immutable IDs) and the environment."
  }

  assert {
    condition     = azurerm_federated_identity_credential.github_environment.issuer == "https://token.actions.githubusercontent.com"
    error_message = "Issuer must be GitHub Actions."
  }

  assert {
    condition     = length(azurerm_federated_identity_credential.github_environment.audience) == 1 && contains(azurerm_federated_identity_credential.github_environment.audience, "api://AzureADTokenExchange")
    error_message = "Audience must be the Entra token exchange audience."
  }
}

run "least_privilege_role" {
  command = apply

  assert {
    condition     = azurerm_role_assignment.github.role_definition_name == "Reader"
    error_message = "Default role must be Reader."
  }

  assert {
    condition     = azurerm_role_assignment.github.scope == "/subscriptions/00000000-0000-0000-0000-000000000000"
    error_message = "Role must be scoped to the current subscription."
  }

  assert {
    condition     = output.azure_client_id == "22222222-2222-2222-2222-222222222222"
    error_message = "azure_client_id output must be the identity's client ID."
  }
}

run "refuses_privilege_granting_roles" {
  command = plan

  variables {
    role_definition_name = "Owner"
  }

  expect_failures = [var.role_definition_name]
}

run "refuses_malformed_repository" {
  command = plan

  variables {
    github_repository = "not a repo"
  }

  expect_failures = [var.github_repository]
}

run "legacy_subject_without_ids" {
  command = plan

  variables {
    github_owner_id      = null
    github_repository_id = null
  }

  assert {
    condition     = azurerm_federated_identity_credential.github_environment.subject == "repo:AnhSangNguyen0102/OpsPilot:environment:azure-dev"
    error_message = "Without IDs the subject must use the legacy name-only format."
  }
}

run "refuses_half_set_ids" {
  command = plan

  variables {
    github_repository_id = null
  }

  expect_failures = [var.github_repository_id]
}
