# Offline tests: mock providers, so no Azure credentials or resources are used.
# Run with `terraform test` from deploy/terraform.

# The azurerm provider parses resource IDs passed between resources, so the
# mocks return IDs with the real Azure shape (fake subscription ID).
mock_provider "azurerm" {
  mock_resource "azurerm_subnet" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/providers/Microsoft.Network/virtualNetworks/vnet-test/subnets/snet-vm"
    }
  }

  mock_resource "azurerm_network_security_group" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/providers/Microsoft.Network/networkSecurityGroups/nsg-test"
    }
  }

  mock_resource "azurerm_public_ip" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/providers/Microsoft.Network/publicIPAddresses/pip-test"
    }
  }

  mock_resource "azurerm_network_interface" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/providers/Microsoft.Network/networkInterfaces/nic-test"
    }
  }
}
mock_provider "random" {}

override_resource {
  target = random_string.acr_suffix
  values = {
    result = "ab12cd"
  }
}

variables {
  location          = "southeastasia"
  allowed_ssh_cidrs = ["203.0.113.7/32"]
  # Well-formed dummy key (all-zero key bytes); no matching private key exists.
  ssh_public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA test@example"
}

run "secure_defaults" {
  command = apply

  assert {
    condition     = azurerm_linux_virtual_machine.main.disable_password_authentication
    error_message = "VM must not allow password login."
  }

  assert {
    condition     = azurerm_container_registry.main.admin_enabled == false
    error_message = "ACR admin user must stay disabled."
  }

  assert {
    condition     = toset(azurerm_network_security_rule.ssh.source_address_prefixes) == toset(["203.0.113.7/32"])
    error_message = "SSH must only be open to allowed_ssh_cidrs."
  }

  assert {
    condition     = azurerm_network_security_rule.ssh.destination_port_range == "22"
    error_message = "The only inbound rule must be SSH on port 22."
  }
}

run "naming_and_tags" {
  command = apply

  variables {
    tags = { owner = "tester" }
  }

  assert {
    condition     = azurerm_container_registry.main.name == "acropspilotdevab12cd"
    error_message = "Unexpected ACR name: ${azurerm_container_registry.main.name}"
  }

  assert {
    condition     = can(regex("^[a-z0-9]{5,50}$", azurerm_container_registry.main.name))
    error_message = "ACR name must be 5-50 lowercase alphanumerics."
  }

  assert {
    condition     = azurerm_resource_group.main.name == "rg-opspilot-dev"
    error_message = "Unexpected resource group name."
  }

  assert {
    condition = (
      azurerm_resource_group.main.tags["managed_by"] == "terraform" &&
      azurerm_resource_group.main.tags["project"] == "opspilot" &&
      azurerm_resource_group.main.tags["owner"] == "tester"
    )
    error_message = "Default tags and extra tags must both be applied."
  }
}

run "rejects_ssh_open_to_internet" {
  command = plan

  variables {
    allowed_ssh_cidrs = ["0.0.0.0/0"]
  }

  expect_failures = [var.allowed_ssh_cidrs]
}

run "rejects_invalid_cidr" {
  command = plan

  variables {
    allowed_ssh_cidrs = ["not-a-cidr"]
  }

  expect_failures = [var.allowed_ssh_cidrs]
}

run "rejects_non_ssh_public_key" {
  command = plan

  variables {
    ssh_public_key = "hunter2"
  }

  expect_failures = [var.ssh_public_key]
}
