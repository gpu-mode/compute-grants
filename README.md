# Compute grants

A small CLI and Python library for agents administering GPU MODE compute grants on [Modal](https://modal.com). Each recipient uses their own Modal account and receives a monthly compute allowance in a restricted environment. The sponsoring workspace pays Modal directly.

The CLI tracks grants locally and manages environments, access, usage reports, and workload cleanup. An agent completes invitations and budget settings through Modal's dashboard.

## Install

```bash
uv tool install --python 3.12 --with-executables-from modal \
  git+https://github.com/gpu-mode/compute-grants.git
```

Supports macOS/Linux and Python 3.11–3.15. Modal is pinned to 1.7.0. This installs both `gpu-grants` and `modal`. Configure a Modal profile authenticated as an Owner or Manager in a dedicated grants workspace before starting. The workspace needs a Team or Enterprise plan for restricted environments and environment budgets.

## Give a grant

An agent follows this sequence for an authorized grant. Replace the example recipient, amount, expiry, profile, and workspace with the agreed values.

```bash
gpu-grants --json init --profile gpu-mode-grants --workspace gpu-mode-grants
gpu-grants --json add alice --email alice@example.com --monthly 100 \
  --until 2027-01-01 --project "Kernel research"
gpu-grants --json show alice
```

Follow the returned `next_actions` in the Modal dashboard:

1. Verify every environment, including `main`, is restricted with default member role **No Access**. Set an overall workspace usage budget.
2. Set `grant-alice`'s monthly compute budget to exactly **$100**, before granting access.
3. Invite `alice@example.com` as a workspace **Member**. After acceptance, verify the matching email and Modal username. Members must not have access to other environments through direct roles or groups.

After observing the saved settings and accepted membership, the agent runs:

```bash
gpu-grants --json activate alice --username alice --setup-confirmed
gpu-grants --json message alice
```

`--setup-confirmed` records the agent's verification of dashboard setup; it is not a request for human approval. If login or workspace permissions block the agent, it reports the specific action needed. `message` produces recipient instructions without sending them.

## Operate and end grants

```bash
gpu-grants --json list
gpu-grants --json show alice
gpu-grants --json usage alice
gpu-grants --json expire
gpu-grants --json expire --apply
gpu-grants --json revoke alice
```

`expire` previews due grants; `--apply` revokes access and attempts workload cleanup. `revoke` ends a grant immediately. Check the result and retry incomplete cleanup. A successful cleanup reports that no running apps or containers were observed; retained storage and reservations still need review.

After reviewing and resolving retained storage/reservations in the dashboard:

```bash
gpu-grants --json close alice --storage-reviewed
```

Expiry is midnight Pacific at the **start** of the `--until` date. The package installs no scheduler: arrange an external job or agent to run `expire --apply` when grants are due. A date in the register alone does not stop access or charges.

## Agent and Python interfaces

`gpu-grants --json <command>` returns a structured result with `ok`, `command`, `message`, `data`, and `next_actions`; failures also include `error` and exit with status 1. Inspect `ok` and follow the next actions; never treat an attempted command as completed work. Existing `list --json` and `usage --json` forms remain supported.

For a Python project, install with `uv add git+https://github.com/gpu-mode/compute-grants.git`, then use the same arguments:

```python
from grants import execute

result = execute(["show", "alice"])
if not result["ok"]:
    print(result["error"])
print(result["next_actions"])
```

Read [AGENTS.md](AGENTS.md) for operating instructions and [the workflow](docs/WORKFLOW.md) for dashboard details. The default register is `~/.local/share/gpu-mode-grants/grants.json`; `--state PATH` selects another file. It contains recipient emails, uses a single-operator lock, and should be backed up privately.

## What the allowance covers

- Grants fund **monthly compute usage**, not a one-time credit transfer or an all-inclusive invoice limit. Environment budgets exclude storage, network egress, and reservations.
- Keep a workspace usage budget as the outer cap. A separate workspace spend limit caps net charges after credits. Shared workspace usage can exhaust the outer cap first.
- Recipients have Contributor access to their environment, including its apps, logs, secrets, and files. Workspace Members cannot access billing or change budgets. Keep production resources in a separate workspace.
- Ending a grant does not cancel the workspace subscription or delete retained resources. Setup confirmation reflects an agent's observation, not a budget API write or continuous configuration audit.

[MIT license](LICENSE). [Modal permissions](https://modal.com/docs/guide/rbac) · [Modal budgets](https://modal.com/docs/guide/budgets)
