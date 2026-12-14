# Azure infrastructure (Terraform)

Task 0.3: one small Linux VM and one Azure Container Registry, used to check
what an Azure for Students subscription allows before the real deployment
(task 7.4 adds k3s via cloud-init).

## What it creates

| Resource | Name | Notes |
|---|---|---|
| Resource group | `rg-opspilot-dev` | Everything lives here; destroy removes it all |
| VNet + subnet | `vnet-opspilot-dev`, `snet-vm` | `10.20.0.0/16`, `10.20.1.0/24` |
| NSG | `nsg-opspilot-dev` | Inbound SSH only, only from `allowed_ssh_cidrs` |
| Public IP | `pip-opspilot-dev` | Standard SKU, static |
| Linux VM | `vm-opspilot-dev` | Ubuntu 24.04, `Standard_B2s` by default, SSH key only |
| Container Registry | `acropspilotdev<random>` | Basic SKU, admin user disabled |

Guardrails enforced by variable validation:
- SSH cannot be opened to `0.0.0.0/0` or `::/0`.
- Password login on the VM is disabled; a valid OpenSSH public key is required.

## Prerequisites

- Terraform >= 1.9 (`winget install Hashicorp.Terraform`)
- Azure CLI (`winget install Microsoft.AzureCLI`), then `az login`
- An SSH key pair: `ssh-keygen -t ed25519`

## Run (PowerShell)

```powershell
cd deploy/terraform
az login
$env:ARM_SUBSCRIPTION_ID = (az account show --query id -o tsv)
Copy-Item terraform.tfvars.example terraform.tfvars   # then edit it
terraform init
terraform plan -out tfplan
terraform apply tfplan
terraform output
```

Check the VM, then tear everything down so it stops costing money:

```powershell
ssh azureuser@<vm_public_ip>
terraform destroy
```

`terraform.tfvars`, state files and `.terraform/` are git-ignored. State is
local for now; a remote backend comes with the CI deployment work.

## Tests (no Azure access needed)

`tests/main.tftest.hcl` uses mock providers, so it runs offline and in CI:

```powershell
terraform init -backend=false
terraform test
```

## Results on Azure for Students

Fill in after the first real `apply` (plan acceptance criterion for task 0.3):

| Item | Value |
|---|---|
| Region that worked | _TODO_ |
| VM size that worked | _TODO_ |
| Regions/sizes refused (quota or policy) | _TODO_ |
| Time for apply / destroy | _TODO_ |
