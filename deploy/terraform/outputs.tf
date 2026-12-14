output "resource_group_name" {
  description = "Resource group holding everything this module creates."
  value       = azurerm_resource_group.main.name
}

output "location" {
  description = "Region the resources were created in."
  value       = azurerm_resource_group.main.location
}

output "vm_size" {
  description = "VM size that was provisioned."
  value       = azurerm_linux_virtual_machine.main.size
}

output "vm_public_ip" {
  description = "Public IP of the VM."
  value       = azurerm_public_ip.vm.ip_address
}

output "ssh_command" {
  description = "Command to log in to the VM."
  value       = "ssh ${var.admin_username}@${azurerm_public_ip.vm.ip_address}"
}

output "acr_name" {
  description = "Container Registry name."
  value       = azurerm_container_registry.main.name
}

output "acr_login_server" {
  description = "Container Registry login server, used as the image prefix."
  value       = azurerm_container_registry.main.login_server
}
