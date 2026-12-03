# Agent instructions

This repository provides an agent-operated CLI/library for authorized Modal compute grants and OpenRouter inference grants. One private JSON register and the same CLI/Python interface support either or both providers. Use the CLI for supported operations and the Modal dashboard for invitations, budgets, and settings the public CLI cannot manage. Finish authorized dashboard work directly when the browser session and permissions allow it.

## Shared workflow

- Establish the provider, recipient email, monthly USD allowance, and exclusive expiry date from the user's request or existing register. Do not invent missing amounts, recipients, providers, or extensions. The sponsor pays the provider; this is not a currency or credit transfer to the recipient.
- Use `gpu-grants --json` or `grants.execute(argv)`. Inspect `ok`, `data`, and `next_actions` after every command. Both expiry and usage can return errors alongside successful work for other grants/providers; preserve partial results and retry outstanding work.
- Select the intended register with `--state PATH`. New registers use `providers.modal` and/or `providers.openrouter`; legacy version-1 root-level Modal profile/workspace and grants without provider tags remain supported. Missing provider tags mean Modal. Use distinct grant names; an email can have one open grant per provider.
- Account setup and funding are separate from local preparation. If the user is arranging accounts later, prepare local configuration and leave automation disabled. Do not provision an account, upgrade a plan, fund credits, or create credentials merely to make a test pass.
- `message NAME` prints recipient instructions and sends nothing. Do not send recipient or support messages unless the user requested delivery.

## Operating an OpenRouter grant

1. Run `init --provider openrouter`, including against an existing Modal register. Run `add NAME --provider openrouter --email EMAIL --monthly USD --until DATE` to stage the grant, then `show NAME`. These steps are offline and issue no key.
2. Before activation, use the authorized sponsor account's Read/write management key, preferably scoped to the intended workspace, through `OPENROUTER_MANAGEMENT_KEY`. Keep it with the operator. An ordinary inference key cannot administer grants; never give a recipient the management key or invite them to the organization for this workflow.
3. Activate only on the operator's local machine with `activate NAME --key-file /absolute/private-directory/new-file`. The parent directory must already exist and be private; the file must be new and outside **every** Git worktree, including ignored directories. Never activate in GitHub Actions or put a raw key in logs, artifacts, the register, or this repository.
4. Activation creates a key with the agreed monthly limit, `limit_reset=monthly`, `include_byok_in_limit=true`, and a native expiry derived from midnight Pacific. It verifies the returned key identity, allowance, and expiry before recording success. The raw key is written only to a mode-0600 file. The register stores the key hash/name and metadata, including the local file path, never the secret.
5. Check `ok` and status before delivering the private key file through an explicitly authorized private channel. `message NAME` contains no key. The recipient uses the ordinary key as `OPENROUTER_API_KEY`; no organization membership is needed.
6. An ambiguous key-creation response must not be retried automatically. Preserve the `activating`/`revoking` state, run `revoke NAME`, and reconcile the original attempt using its recorded key name/hash. A missing key in one listing does not prove it was never created. Resolve and close the original grant before adding a replacement; never edit away the interrupted state to issue another key.

Monthly limits reset at midnight UTC on the first, separately from the Pacific expiry date. Usage reports contain OpenRouter credit spend and a separate BYOK inference-cost estimate; the latter is not a provider invoice. This adapter supports only the current UTC month's counters. Keep private snapshots for historical reporting. The API's update operation does not support changing native expiry, and this CLI has no renewal command. See [docs/OPENROUTER.md](docs/OPENROUTER.md).

## Operating a Modal grant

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
- For OpenRouter, native key expiry ends inference access. `revoke NAME` disables the key and reads it back to verify that it is disabled; it does not delete the key. After verified revocation, `close NAME` needs no storage-review flag. Closing is local bookkeeping, not deletion or a refund.
- For Modal, `revoke NAME` removes access and attempts to stop the grant's apps. Inspect errors and retry incomplete cleanup. Do not label a grant finished while its result still reports outstanding work.
- Successful Modal workload cleanup means no running apps/containers were observed. It does not prove all future charges are zero or remove retained storage/reservations.
- Review retained Modal resources in the dashboard. Honor retention or deletion instructions; remove resources only when authorized. Record completion with `close NAME --storage-reviewed` after the review is complete.

## Boundaries and reporting

- Modal 1.7.0 is pinned. Keep command/schema assumptions aligned with that version. Do not invent budget or invitation CLI commands, use private account APIs, or treat `environment list` as evidence of restriction flags or budgets it does not return.
- The Modal adapter checks the configured profile/workspace and rejects credential/server overrides. Do not disable these checks to make a command pass. Never print or commit provider credentials. OpenRouter management credentials and recipient keys must remain separate; only a recipient's inference key may be delivered through an authorized private channel.
- Modal budget changes require Workspace Owner or Manager access. Do not promise billing-data isolation from role names: service-user credentials can read billing summaries, and human Member access to those APIs is not verified by this workflow. Verify the intended recipient credential before making a billing-privacy claim. Contributor access includes the grant environment's secrets and files. Workloads can access other unrestricted environments; all environments must remain restricted.
- Modal budgets are soft scheduling limits, checked against cached usage when new containers are scheduled. Existing work may continue and usage can overshoot. The tool adds no budget watchdog. Storage, egress, reservations, subscription fees, and credit accounting are separate. Do not promise an exact-dollar stop, transferred credit balance, lifetime allowance, or all-inclusive spending limit.
- Modal setup and manager-only creation confirmations are observations, not remote enforcement or continuous verification. Older active Modal grants without `manager_only_creation_confirmed_at` receive an audit next action from `show`; investigate it rather than assuming isolation. Report what you checked, what changed, and anything still pending.
- Keep the local JSON register and recipient information private. Do not commit state files, `.modal.toml`, tokens, raw OpenRouter keys, or screenshots containing secrets to this public repository. A separately authorized private operations repository may retain state and sanitized usage snapshots, never credentials or raw keys.

## Development

Use macOS/Linux with Python 3.11–3.15. Run `uv sync --group dev` and `uv run pytest` for local checks. Keep tests offline by mocking provider calls; run live account/workspace mutations only when explicitly in scope. Do not imply production or end-to-end live verification from mocked tests.

Keep shared JSON storage/validation in `grants/core.py`, command orchestration in `grants/cli.py`, and provider behavior in `grants/providers/`. Preserve the structured `execute(argv)` result, noninteractive `--json` interface, and existing Modal commands. Changes should keep partial operations recoverable, initialize provider credentials lazily, isolate failures per grant/provider, verify remote outcomes before recording success, and avoid coupling Modal workload cleanup to successful role mutation. Never automatically retry a potentially successful OpenRouter key-creation POST.
