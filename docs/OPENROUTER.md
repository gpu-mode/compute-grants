# OpenRouter inference grants

An OpenRouter grant gives a recipient an ordinary inference API key with a monthly limit and native expiry. Requests use the sponsor's OpenRouter account and funding. The recipient needs no organization invitation and receives no management key or transferred credit balance.

The same private JSON register can contain Modal and OpenRouter grants. Each grant identifies its provider; existing Modal grants without a provider tag continue to work. Provider failures are isolated during bulk expiry and usage operations.

## Prepare now, connect an account later

These commands operate locally and need no account or credential:

```bash
gpu-grants --json init --provider openrouter
gpu-grants --json add alice-openrouter --provider openrouter \
  --email alice@example.com --monthly 100 --until 2027-01-01 \
  --project "Inference research"
gpu-grants --json show alice-openrouter
```

Use `--state /absolute/path/to/grants.json` before the command when operating a shared program register. `init --provider openrouter` also works on an existing Modal register and adds an empty `providers.openrouter` configuration. It does not create an OpenRouter account, management key, inference key, or payment. `add` stages a grant in `setup` status. Keep any daily automation disabled until the intended provider accounts and credentials are ready.

Names are unique across the register. The same email may have one open Modal grant and one open OpenRouter grant, using different names. The email records the intended recipient; these commands send no email.

## Activate when the account is ready

Arrange the sponsor account and funding separately. Obtain an OpenRouter **Read/write management key**, preferably scoped to the intended workspace, and load it as `OPENROUTER_MANAGEMENT_KEY` without printing or committing it. The management key stays with the operator. Account funding and credit purchases are not automated by this package.

On the operator's local machine, choose a new file in an existing private directory outside every Git worktree, including ignored directories. The CLI refuses an existing file or a missing parent directory:

```bash
gpu-grants --json activate alice-openrouter \
  --key-file /absolute/private-directory/alice-openrouter.key
gpu-grants --json show alice-openrouter
gpu-grants --json message alice-openrouter
```

Activation sends a single key-creation request with:

| Setting | Value |
| --- | --- |
| `limit` | Agreed monthly USD allowance |
| `limit_reset` | `monthly` |
| `include_byok_in_limit` | `true` |
| `expires_at` | Midnight Pacific at the start of `--until`, converted to UTC |

For example, `--until 2027-01-01` means January 1 at 00:00 PST (`2027-01-01T08:00:00Z`). The allowance uses a separate UTC calendar-month boundary; it resets on the first at 00:00 UTC, not on the activation anniversary.

The CLI writes the raw recipient key only to the new file with mode `0600`, then verifies the remote key's identity, limit, reset interval, BYOK setting, and expiry before recording `active`. The register stores the generated `key_name`, `key_hash`, timestamps, and `key_file` path; it never stores the raw secret. Neither JSON output nor `message` prints the key.

Deliver the private file only after successful activation and only through an authorized private channel. The recipient uses it as `OPENROUTER_API_KEY` with `https://openrouter.ai/api/v1`. Never paste it into this repository, GitHub logs, workflow outputs, or artifacts. Do not run key activation in GitHub Actions. A daily job needs only the management key to expire grants and read usage; it must not create recipient keys.

## Usage and accounting

```bash
gpu-grants --json usage alice-openrouter
gpu-grants --json usage
```

The report distinguishes:

- `metered_cost`: OpenRouter credit spend, including any BYOK platform fees.
- `byok_inference_cost_estimate`: the separate estimate of inference billed through external BYOK providers; it is not their invoice.
- `limit_remaining_usd`: the provider-reported remaining limit. Creation enables BYOK inference estimates in that limit.

Do not add these fields and label the result an OpenRouter invoice, or subtract credit spend alone from the allowance and present that as verified remaining access. Account funding, provider billing, and key-limit accounting serve different purposes.

This adapter reports only the **current UTC calendar month** from per-key counters. A historical `--month` returns an error. Preserve timestamped private usage snapshots before counters reset if historical reporting is needed; the package does not reconstruct prior months. Bulk `usage` keeps successful reports in `data` even when another grant/provider fails. Inspect both `ok` and `data`.

## Expiry, revocation, and recovery

```bash
gpu-grants --json expire
gpu-grants --json expire --apply
gpu-grants --json revoke alice-openrouter
gpu-grants --json close alice-openrouter
```

Native key expiry ends access at the configured instant. An external expiry job additionally disables due keys and records cleanup. `revoke` sets `disabled=true` and reads the key back to confirm it; the key is retained rather than deleted. `close` is allowed after verified revocation and needs no Modal storage-review flag. It does not refund spend or delete provider records.

The update API does not support changing `expires_at`, and this package has no renewal command. For a newly authorized grant, revoke and close the old grant, then create a replacement with a new name and agreed expiry.

Key creation is not automatically retried after an ambiguous response. A timeout may occur after OpenRouter has created the key. The register retains `activating` status and a generated name, plus a hash if one was received. Do not clear that state or rerun creation to get another key. Run `revoke NAME`: if the hash is missing, the CLI searches for the recorded name, disables the matching key, and verifies the result. If it cannot find exactly one match, reconcile the original account/workspace and key before proceeding. Absence from a listing alone does not prove revocation.

The same recovery applies if writing the secret file or verifying the key fails. Do not deliver an unverified key. Preserve the register, finish revocation, close the original grant, and only then add a replacement. Existing secret files are never overwritten.

Explicit creation rejections with HTTP 400, 401, 403, 422, or 429 return the grant to `setup`. Correct the input or credentials, or wait for a rate limit to clear, before retrying activation. The CLI never retries creation automatically. A truncated or malformed HTTP response remains ambiguous and preserves the interrupted creation state for reconciliation.

## Provider references

- [Management API keys](https://openrouter.ai/docs/guides/overview/auth/management-api-keys)
- [Create a key](https://openrouter.ai/docs/api/api-reference/api-keys/create-a-new-api-key)
- [Get a key and usage counters](https://openrouter.ai/docs/api/api-reference/api-keys/get-a-single-api-key)
- [Update a key](https://openrouter.ai/docs/api/api-reference/api-keys/update-an-api-key)
- [List keys for reconciliation](https://openrouter.ai/docs/api/api-reference/api-keys/list-api-keys)
- [Capping shared agent keys](https://openrouter.ai/docs/guides/best-practices/capping-shared-agent-keys)
