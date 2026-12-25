# New pods cannot pull their image (ImagePullBackOff)

## Symptoms
Alert ShopLiteRolloutStuck. Kubernetes events show ErrImagePull or ImagePullBackOff, "not found" or "manifest unknown". Golden signals stay normal: the old pod keeps serving until a new one is ready.

## Confirm
`get_recent_deploys` lists a rollout just before the alert whose `new_image` has a tag that differs from `old_image`. A wrong tag is a configuration mistake (k8s_config), not a bug in the application.

## Action
`rollback_deploy` of that Deployment to the previous revision. Then correct the tag or push the missing image. If the tag exists, check the registry credentials.
