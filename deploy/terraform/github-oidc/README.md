# GitHub Actions → Azure login with OIDC (task 0.4)

Lets GitHub Actions log in to Azure **without any stored secret**. GitHub gives
each job a short-lived OIDC token; Microsoft Entra exchanges it for an Azure
token only if the token's subject matches the federated credential here.

## What it creates

| Resource | Name | Notes |
|---|---|---|
| Resource group | `rg-opspilot-ci` | Separate from the VM stack, which is destroyed after tests |
| User-assigned managed identity | `id-opspilot-ci-github` | Free; cannot have a client secret |
| Federated credential | `github-azure-dev` | Trusts only `repo:AnhSangNguyen0102@275095696/OpsPilot@1495740516:environment:azure-dev` |
| Role assignment | Reader on the subscription | Enough for `az account show`; widened later (task 7.4) |

Why a managed identity instead of an App registration: it lives in a resource
group we own, leaves nothing in the (school) Entra directory, and can never get
a password. Roles that can grant permissions (Owner, User Access Administrator)
are refused by variable validation.

Why an environment subject instead of a branch: only jobs that declare
`environment: azure-dev` can log in, so pull request jobs never get Azure
access. The workflow `.github/workflows/azure-login-check.yml` runs on manual
trigger only.

## Run (PowerShell)

```powershell
cd deploy/terraform/github-oidc
az login --tenant <your-tenant-domain>
$env:ARM_SUBSCRIPTION_ID = (az account show --query id -o tsv)
terraform init
terraform plan -out tfplan
terraform apply tfplan
terraform output
```

Then in GitHub: **Settings → Secrets and variables → Actions → Variables** →
add `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` with the
output values. They are identifiers, not secrets, so repository *variables*
are used. The `azure-dev` environment is created automatically the first time
the workflow runs; restrict it to the `main` branch under
**Settings → Environments → azure-dev → Deployment branches**.

Run **Actions → Azure login check → Run workflow**. Success = the job prints
the subscription name and `Enabled`.

## Subject format

GitHub's OIDC subject now embeds immutable IDs:
`repo:<owner>@<owner_id>/<repo>@<repo_id>:environment:<env>`. The first run
with the name-only subject failed with `AADSTS700213: No matching federated
identity record found`, and the error message shows the exact subject GitHub
sent. The IDs are public; read them with
`curl https://api.github.com/repos/<owner>/<repo>` (`owner.id` and `id`).
Setting `github_owner_id` and `github_repository_id` to `null` falls back to
the legacy format.

## Tests (offline)

```powershell
terraform init -backend=false
terraform test
```

## Notes

- State is local (`terraform.tfstate`, git-ignored). Keep it: it is the only
  record Terraform has of this identity. Losing it means importing or
  recreating the resources.
- The workflow prints no IDs, because logs of a public repository are public.
