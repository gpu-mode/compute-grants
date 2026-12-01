# Modal grant workflow

An agent administers grants through the `gpu-grants` CLI/library and Modal's dashboard. The dashboard steps are part of the agent's task; they are not a default handoff to a human operator.

## Prepare the workspace

Use a dedicated shared workspace, separate from production runners, on a Team or Enterprise plan. Configure an authenticated Modal profile for an Owner or Manager and bind the register with `gpu-grants --json init --profile PROFILE --workspace WORKSPACE`.

In the dashboard:

1. Make every environment, including `main`, restricted and set its default member role to No Access.
2. Set an overall monthly workspace **usage budget**, which caps usage before credits. If an out-of-pocket ceiling is also requested, set the separate **spend limit**, which applies after credits.
3. Check that group memberships do not give recipients access to other environments.

Do not grant access based only on environment names. An environment is not bound to an email, and the CLI's environment listing does not expose its budget or restriction/default-role settings.

## Create and activate

```bash
gpu-grants --json add alice --email alice@example.com --monthly 100 \
  --until 2027-01-01 --project "Kernel research"
gpu-grants --json show alice
```

`add` records the grant and creates `grant-alice` as restricted with default role No Access. Read the result and `show` output before proceeding, especially after a failed or interrupted command.

The agent then performs and verifies these dashboard steps:

1. Open the configured workspace's environment settings and set `grant-alice`'s monthly compute budget to exactly $100. Confirm the saved value. An unset environment budget can inherit the larger workspace limit.
2. Recheck the workspace isolation setup, including `main` and any environments created since the last grant.
3. Invite `alice@example.com` as a **Member**. If already invited, inspect the existing invitation rather than sending duplicates. Membership acceptance is a recipient dependency; an invitation alone is insufficient.
4. Once accepted, verify the email and Modal username identify the intended Member. Confirm no other environment or group grants broader access.

After those observations:

```bash
gpu-grants --json activate alice --username alice --setup-confirmed
gpu-grants --json show alice
gpu-grants --json message alice
```

Replace `alice` with the actual Modal username. `--setup-confirmed` records the agent's completed checks. It does not require an additional user approval or automatically write or read back a budget through an API.

Check activation's `ok` result. `message` generates instructions to authenticate with the recipient's own Modal account and run in the grant environment. It does not send an email or chat message. Deliver it only when requested.

## Monitor and expire

```bash
gpu-grants --json usage alice
gpu-grants --json expire
gpu-grants --json expire --apply
```

Usage reports contain metered costs and breakdowns, not a guaranteed remaining compute allowance. Environment budgets cover compute; storage, network egress, and reservations are excluded. The shared workspace usage budget remains the outer cap.

The expiry date is exclusive, at midnight Pacific at the start of that date. `expire` is a preview; `expire --apply` performs due work. Arrange an external schedule when ongoing enforcement is requested. This package does not install one, and storing an expiry date does not itself revoke access.

## Revoke and close

```bash
gpu-grants --json revoke alice
gpu-grants --json show alice
```

Inspect the result. Revocation removes access and attempts to stop apps in the grant environment. Retry interrupted or incomplete cleanup; investigate remaining workloads in the dashboard. Removing access alone does not stop existing workloads.

After successful workload cleanup, inspect retained storage and reservations. Preserve or delete them according to the user's retention instructions. Only then record completion:

```bash
gpu-grants --json close alice --storage-reviewed
```

Closing records the review; it does not delete resources or cancel the workspace subscription. Even successful cleanup only establishes that no running apps/containers were observed at verification time.

## When the agent needs help

Continue authorized setup directly when the dashboard session allows it. If a login challenge, missing role, unspecified grant term, or pending recipient acceptance blocks progress, identify that dependency and the exact next action. Leave the grant in its current state and do not substitute an unverified confirmation.

References: [Workspace invitations](https://modal.com/docs/guide/workspaces) · [Environment CLI](https://modal.com/docs/cli/latest/environment) · [Permissions](https://modal.com/docs/guide/rbac) · [Budgets](https://modal.com/docs/guide/budgets)
