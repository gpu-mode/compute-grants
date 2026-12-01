# Agent instructions

This repository provides an agent-operated CLI/library for authorized Modal compute grants. Use the CLI for supported operations and the Modal dashboard for invitations, budgets, and settings the public CLI cannot manage. Finish authorized dashboard work directly when the browser session and permissions allow it.

## Operating a grant

1. Establish the recipient email, monthly USD compute allowance, exclusive expiry date, and dedicated grants workspace/profile from the user's request or existing register. Do not invent missing amounts, recipients, or grant extensions.
2. Use `gpu-grants --json init`, `add`, and `show NAME`. Inspect `ok`, `data`, and `next_actions` after each command. The Python equivalent is `grants.execute(argv)`, which returns the structured result directly.
3. Before inviting any recipient, enable and verify manager-only environment creation for the configured workspace. There is no public CLI setter. Use a dashboard control only if it actually exists; otherwise Modal must enable and confirm the restriction. Existing environment roles do not prevent Members from creating a new environment. Report missing enablement as a blocking dependency; do not invent a control or claim it is enabled.
4. Follow `next_actions` through the dashboard. Confirm all environments, including `main`, are restricted with default member role No Access. Configure the agreed workspace usage budget and the grant's exact monthly compute budget before enabling access. Team or Enterprise is required; do not upgrade a Starter workspace without authorization.
5. Invite the specified email as a workspace Member only after these checks. Wait for the recipient to accept, then verify the email, Modal username, and Member role. Do not substitute an Owner, Manager, or another account. Remove unintended access to other environments within the authorized scope; otherwise report the blocking access.
6. Run `activate NAME --username USERNAME --setup-confirmed --manager-only-creation-confirmed` only after completing both verifications. These flags record local attestations, including `manager_only_creation_confirmed_at`; they neither enable remote controls nor create a human permission checkpoint. Do not ask the user to perform steps you can complete with the available authorized browser session.
7. Verify activation succeeded. `message NAME` prints recipient instructions; it does not send them. Do not send recipient or support messages unless the user requested delivery.

If the recipient has not accepted an invitation, report that pending dependency and leave the grant in setup. If authentication or workspace permissions prevent a required dashboard action, explain the specific login or access action needed from the user. Do not bypass authentication or claim completion from a submitted but unverified form.

## Expiry and cleanup

- `--until YYYY-MM-DD` is exclusive: expiry occurs at midnight Pacific at the start of that date.
- `expire` previews work. `expire --apply` executes due revocations and retries interrupted cleanup. The package does not install or run a scheduler. Use an authorized external scheduler or agent when ongoing expiry enforcement is requested.
- `revoke NAME` removes access and attempts to stop the grant's apps. Inspect errors and retry incomplete cleanup. Do not label a grant finished while its result still reports outstanding work.
- Successful workload cleanup means no running apps/containers were observed. It does not prove all future charges are zero or remove retained storage/reservations.
- Review retained resources in the dashboard. Honor retention or deletion instructions; remove resources only when authorized. Record completion with `close NAME --storage-reviewed` after the review is complete.

## Boundaries and reporting

- Modal 1.7.0 is pinned. Keep command/schema assumptions aligned with that version. Do not invent budget or invitation CLI commands, use private account APIs, or treat `environment list` as evidence of restriction flags or budgets it does not return.
- The CLI checks the configured profile/workspace and rejects credential/server overrides. Do not disable these checks to make a command pass. Never print, commit, or pass along credentials.
- Workspace Members have no billing access, but Contributor access includes the grant environment's secrets and files. Workloads can access other unrestricted environments; all environments must remain restricted.
- Budgets are soft scheduling limits, checked against cached usage when new containers are scheduled. Existing work may continue and usage can overshoot. The tool adds no budget watchdog. Storage, egress, reservations, subscription fees, and credit accounting are separate. Do not promise an exact-dollar stop, transferred credit balance, lifetime allowance, or all-inclusive spending limit.
- Setup and manager-only creation confirmations are observations, not remote enforcement or continuous verification. Older active grants without `manager_only_creation_confirmed_at` receive an audit next action from `show`; investigate it rather than assuming isolation. Report what you checked, what changed, and anything still pending.
- Keep the local JSON register and recipient information private. Do not commit state files, `.modal.toml`, tokens, or screenshots containing secrets.

## Development

Use macOS/Linux with Python 3.11–3.15. Run `uv sync --group dev` and `uv run pytest` for local checks. Keep tests offline by mocking Modal calls; run live workspace mutations only when explicitly in scope. Do not imply production or end-to-end live verification from mocked tests.

Preserve the structured `execute(argv)` result and noninteractive `--json` CLI interface. Changes should keep partial operations recoverable, verify remote outcomes before recording success, and avoid coupling workload cleanup to successful role mutation.
