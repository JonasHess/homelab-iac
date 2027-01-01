# AWS (OpenTofu)

OpenTofu modules for AWS resources that more than one environment needs: shared building blocks under `aws/modules/`, and, once a chart's AWS resources are used by several environments, a module per app under `aws/apps/<app>` (same name as the Helm chart). Resources only one environment uses live in that environment's repo.

Nothing here is applied automatically: ArgoCD and the chart CI ignore this folder. Each environment repo holds a root configuration that calls the modules it uses, configures the provider (account, regions, credentials) and the state backend, and is planned and applied by hand.

Rules for modules:

- No account IDs, no provider blocks, no backend. Everything account-specific is an input or lives in the environment repo.
- Resource names are inputs (an app module may default to the app's usual name), so an environment can import what it already has.
- No secrets in code: this repository is public.

Use from an environment repo:

```hcl
module "ecr_my_app" {
  source = "git::https://github.com/JonasHess/homelab-iac.git//aws/modules/ecr-repository?ref=main"
  name   = "my-app"
}
```

| Module | Creates |
|---|---|
| `modules/ecr-repository` | ECR repository with a lifecycle policy: keeps the newest `keep_tagged_images` tagged images (default 3) and expires untagged images after `untagged_expire_days` (default 7). Per-platform manifests of a live multi-platform image are never expired. |
| `apps/paperlessgpt` | S3 bucket for Textract OCR uploads (leftovers expire after `object_expiration_days`, default 1) and the IAM user with only the S3 and Textract calls paperless-gpt makes; other policies on that user are removed. The access key is created outside OpenTofu. Input: `bucket_name`. |
| `apps/alexa-smarthome-skill` | Lambda function for the Alexa Smart Home skill with its execution role (logs only), log group with retention (`log_retention_days`, default 30) and the invoke permission for the skill. The code is deployed by the chart's job; OpenTofu creates a stub and then ignores code changes. Inputs: `skill_id`; pass the region through `providers`. |
| `modules/alexa-skill-lambda` | Generic Lambda for an Alexa skill (custom or smart home via `invoke_principal`): execution role with exactly `execution_policy_arns`, log group with retention, invoke permission for `skill_id`. Code and environment are owned by whoever deploys the function and ignored after creation. |
