# These are identifiers, not secrets: set them as GitHub repository variables
# AZURE_CLIENT_ID, AZURE_TENANT_ID and AZURE_SUBSCRIPTION_ID.

output "azure_client_id" {
  description = "Client ID of the CI identity (GitHub variable AZURE_CLIENT_ID)."
  value       = azurerm_user_assigned_identity.github.client_id
}

output "azure_tenant_id" {
  description = "Tenant ID (GitHub variable AZURE_TENANT_ID)."
  value       = azurerm_user_assigned_identity.github.tenant_id
}

output "azure_subscription_id" {
  description = "Subscription ID (GitHub variable AZURE_SUBSCRIPTION_ID)."
  value       = data.azurerm_subscription.current.subscription_id
}

output "github_subject" {
  description = "Token subject the federated credential accepts."
  value       = local.github_subject
}
