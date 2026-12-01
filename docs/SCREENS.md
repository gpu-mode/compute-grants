# Modal setup screens

Captured December 1, 2026. These are actual UI screenshots, cropped at capture time to exclude workspace names, member identities, balances, and account navigation. They contain no example grant that has been activated.

## Environment access and budgets

Open **Settings → Environments → Manage** for the grant environment. The inspected workspace is on Starter, so both environment budgets and restricted environments show an **Upgrade to Team** requirement. This screenshot documents that prerequisite; it does not imply an upgrade has been purchased.

![Environment settings showing the Team requirement for budgets and restricted environments](screenshots/modal-environment-controls.jpg)

On a supported plan, the agent configures the grant's monthly compute budget and verifies restricted access with default role **No Access**. The budget limits new scheduling; cached usage and running workloads can cause overshoot.

## Workspace creation policy

The inspected **Environments → Workspace defaults** screen shows only **Block unauthenticated resources**. That setting controls public URLs; it does not prevent Members from creating environments.

![Workspace defaults showing the available public-URL control](screenshots/modal-workspace-defaults.jpg)

Manager-only environment creation must be enabled and verified **before inviting recipients**. The inspected UI did not expose that control, and Modal 1.7.0 has no public CLI setter. If the target workspace does not expose it, obtain enablement and confirmation from Modal. Do not substitute the public-URL switch or an existing environment's access roles for this policy.

After verification, the agent records it with `activate --setup-confirmed --manager-only-creation-confirmed`. The flags record observations; they do not configure Modal.
