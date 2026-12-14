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
| Linux VM | `vm-opspilot-dev` | Ubuntu 24.04, `Standard_B2s_v2` (2 vCPU, 8 GB) by default, SSH key only |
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

First real run: 2026-12-14 (task 0.3).

| Item | Value |
|---|---|
| Region that worked | `koreacentral` |
| VM size that worked | `Standard_B2s_v2` (2 vCPU, 8 GB); Ubuntu 24.04.5 booted, 7.7 GiB RAM visible |
| Container Registry | Basic SKU created in `koreacentral`, admin user disabled |
| Regions allowed by policy | `centralindia`, `malaysiawest`, `indiasouthcentral`, `koreacentral`, `uaenorth` (policy "Allowed resource deployment regions"); everything else, including `southeastasia`, fails with `RequestDisallowedByAzure` |
| VM sizes refused | `Standard_B2s` and `Standard_B2ms` are `NotAvailableForSubscription` in every allowed region except `indiasouthcentral`; `malaysiawest` offers no B2 size at all |
| Quota (koreacentral) | 6 regional vCPU, 10 vCPU for the Bsv2 family |
| Time for apply | about 2 minutes (VM 50 s) |

How to re-check what a subscription allows:

```powershell
az policy assignment list --disable-scope-strict-match --query "[].parameters.listOfAllowedLocations.value" -o json
az vm list-skus --location koreacentral --resource-type virtualMachines --all --query "[?starts_with(name,'Standard_B2')].{name:name, restricted:join(',', restrictions[].reasonCode)}" -o table
az vm list-usage --location koreacentral -o table
```

### Known issue: SSH from a home connection with rotating IPs

Some ISPs send each connection out through a different public IP, so a single
`/32` in `allowed_ssh_cidrs` does not match reliably and SSH times out even
though the VM is healthy. Check with two services
(`Invoke-RestMethod https://api.ipify.org` and `https://ifconfig.me/ip`); if
they disagree, the IP is rotating. The VM can still be checked without any
inbound port:

```powershell
az vm run-command invoke -g rg-opspilot-dev -n vm-opspilot-dev --command-id RunShellScript --scripts "uname -a; free -h"
```
