"""Bounded inference keys; management credentials stay with the operator."""

from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation
import http.client
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from ..core import GrantError, PACIFIC, expired, now, timestamp


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _HTTPError(GrantError):
    def __init__(self, method, status):
        super().__init__(f"OpenRouter {method} failed (HTTP {status}); no success was recorded.")
        self.status = status


def _secret_path(value):
    if not value:
        raise GrantError("Activation requires --key-file pointing to a new private file outside Git worktrees.")
    candidate = Path(value).expanduser().absolute()
    try:
        parent = candidate.parent.resolve(strict=True)
    except OSError:
        raise GrantError("The key-file parent directory must already exist.") from None
    path = parent / candidate.name
    if not parent.is_dir() or os.path.lexists(path):
        raise GrantError("The key-file must be a new file in an existing directory; existing files are never overwritten.")
    if any(os.path.lexists(directory / ".git") for directory in (parent, *parent.parents)):
        raise GrantError("The key-file must be outside every Git worktree, including ignored directories.")
    return path


def _write_secret(path, secret, parent_fd):
    try:
        if not os.path.samestat(os.stat(path.parent), os.fstat(parent_fd)):
            raise OSError("Key-file directory changed")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
        with os.fdopen(fd, "w") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(secret + "\n")
            out.flush()
            os.fsync(out.fileno())
    except OSError:
        raise GrantError("Could not save the new key privately. Revoke this grant before creating a replacement.") from None


def _instant(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError("Timezone required")
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise GrantError("OpenRouter returned an invalid native expiry; revoke the grant.") from None


def _amount(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise InvalidOperation
        return amount
    except (InvalidOperation, ValueError):
        raise GrantError("OpenRouter returned an invalid monetary amount; no success was recorded.") from None


class OpenRouterProvider:
    def __init__(self, config):
        self.config = config

    def init(self):
        """Setup is local; the management key is required only for remote operations."""

    def _token(self):
        token = os.environ.get("OPENROUTER_MANAGEMENT_KEY", "").strip()
        if not token or "\n" in token or "\r" in token:
            raise GrantError("Set OPENROUTER_MANAGEMENT_KEY to an OpenRouter Read/write management key.")
        return token

    def _request(self, method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request("https://openrouter.ai/api/v1" + path, data=body,
                                         headers={"Authorization": "Bearer " + self._token(),
                                                  "Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=30) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            raise _HTTPError(method, exc.code) from None
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError):
            raise GrantError(f"OpenRouter {method} failed or returned invalid JSON. The operation may have applied; "
                             "inspect the grant before retrying.") from None
        if not isinstance(result, dict):
            raise GrantError("OpenRouter returned an unexpected response; no success was recorded.")
        return result

    def _hash(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise GrantError("OpenRouter key hash is missing or invalid; no success was recorded.")
        return value

    def _get(self, grant):
        key_hash = self._hash(grant.get("key_hash"))
        data = self._request("GET", "/keys/" + key_hash).get("data")
        if not isinstance(data, dict) or data.get("hash") != key_hash or data.get("name") != grant["key_name"]:
            raise GrantError("OpenRouter key identity could not be verified; inspect the grant.")
        if self.config.get("workspace_id") and data.get("workspace_id") != self.config["workspace_id"]:
            raise GrantError("OpenRouter returned a key from an unexpected workspace.")
        return data

    def add(self, grant, register):
        if _amount(grant["monthly_usd"]) >= 1_000_000:
            raise GrantError("OpenRouter monthly allowances must be less than $1,000,000.")
        grant.update(status="setup", key_hash=None)
        register.data["grants"][grant["name"]] = grant
        register.save()

    def activate(self, args, grant, register):
        if grant["status"] != "setup" or grant.get("creation_attempted_at") or grant.get("key_hash"):
            raise GrantError("This grant already has a key or an interrupted creation attempt. Revoke it, close it, "
                             "then add a replacement grant; creation is never retried automatically.")
        if expired(grant):
            raise GrantError("This grant has expired; create a new grant with an authorized future expiry.")
        path = _secret_path(getattr(args, "key_file", None))
        self._token()
        try:
            parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            raise GrantError("Cannot open the private key-file directory; no key was created.") from None
        try:
            if _secret_path(path) != path or not os.path.samestat(os.stat(path.parent), os.fstat(parent_fd)):
                raise GrantError("The key-file directory changed; no key was created.")
            self._activate(grant, register, path, parent_fd)
        finally:
            os.close(parent_fd)

    def _activate(self, grant, register, path, parent_fd):
        expiry = datetime.combine(datetime.fromisoformat(grant["until"]).date(), time.min, PACIFIC)
        expiry = expiry.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        register.update(grant, status="activating", key_name="compute-grant-" + grant["name"] + "-" + uuid.uuid4().hex,
                        creation_attempted_at=timestamp(), expires_at=expiry)
        payload = dict(name=grant["key_name"], limit=float(_amount(grant["monthly_usd"])),
                       limit_reset="monthly", include_byok_in_limit=True, expires_at=expiry)
        if self.config.get("workspace_id"):
            payload["workspace_id"] = self.config["workspace_id"]
        try:
            result = self._request("POST", "/keys", payload)
        except _HTTPError as exc:
            if exc.status in {400, 401, 403, 422, 429}:
                for field in ("creation_attempted_at", "key_name", "expires_at"):
                    grant.pop(field, None)
                register.update(grant, status="setup")
            raise
        data = result.get("data")
        key_hash = self._hash(data.get("hash") if isinstance(data, dict) else None)
        register.update(grant, key_hash=key_hash)
        secret = result.get("key")
        if not isinstance(secret, str) or not secret or "\n" in secret or "\r" in secret:
            raise GrantError("OpenRouter did not return a usable secret. Revoke the grant before creating a replacement.")
        _write_secret(path, secret, parent_fd)
        register.update(grant, key_file=str(path))
        verified = self._get(grant)
        if (verified.get("disabled") is not False or _amount(verified.get("limit")) != _amount(grant["monthly_usd"])
                or verified.get("limit_reset") != "monthly" or verified.get("include_byok_in_limit") is not True
                or _instant(verified.get("expires_at")) != _instant(expiry)):
            raise GrantError("The new key's allowance or expiry could not be verified. Do not deliver it; revoke the grant.")
        register.update(grant, status="active", activated_at=timestamp())

    def _find(self, grant):
        found, offset = [], 0
        while True:
            params = dict(include_disabled="true", include_expired="true", offset=offset)
            if self.config.get("workspace_id"):
                params["workspace_id"] = self.config["workspace_id"]
            page = self._request("GET", "/keys?" + urllib.parse.urlencode(params)).get("data")
            if not isinstance(page, list) or any(not isinstance(key, dict) for key in page):
                raise GrantError("OpenRouter key listing could not be verified.")
            found.extend(key for key in page if key.get("name") == grant["key_name"])
            if len(found) > 1:
                raise GrantError("Multiple OpenRouter keys match this grant; reconcile them before retrying revoke.")
            if len(page) < 100:
                break
            offset += 100
        if len(found) != 1:
            raise GrantError("The attempted key was not found. Verify the management account/workspace and reconcile "
                             "the interrupted creation; absence alone does not prove revocation.")
        return self._hash(found[0].get("hash"))

    def revoke(self, grant, register):
        if grant["status"] in {"revoked", "closed"}:
            return
        register.update(grant, status="revoking")
        if grant.get("creation_attempted_at") or grant.get("key_hash"):
            if not grant.get("key_hash"):
                register.update(grant, key_hash=self._find(grant))
            self._get(grant)
            self._request("PATCH", "/keys/" + self._hash(grant["key_hash"]), {"disabled": True})
            if self._get(grant).get("disabled") is not True:
                raise GrantError("OpenRouter did not confirm the key is disabled; retry revoke.")
        register.update(grant, status="revoked", revoked_at=timestamp())

    def usage(self, grant, month=None):
        current_month = now().astimezone(timezone.utc).strftime("%Y-%m")
        if month is not None and month != current_month:
            raise GrantError("OpenRouter key usage reports only the current UTC calendar month; historical --month is unavailable.")
        data = self._get(grant)
        credit, byok = _amount(data.get("usage_monthly")), _amount(data.get("byok_usage_monthly"))
        return dict(name=grant["name"], provider="openrouter", monthly_allowance_usd=grant["monthly_usd"],
                    month=current_month, month_timezone="UTC", fetched_at=timestamp(), metered_cost=str(credit),
                    metered_cost_breakdown={"openrouter_credit_spend": str(credit)},
                    byok_inference_cost_estimate=str(byok), include_byok_in_limit=data.get("include_byok_in_limit"),
                    limit_remaining_usd=data.get("limit_remaining"), native_limit_usd=data.get("limit"),
                    native_limit_reset=data.get("limit_reset"), native_expires_at=data.get("expires_at"),
                    disabled=data.get("disabled"),
                    note="Credit spend includes BYOK platform fees. External BYOK inference estimates are separate "
                         "and are not provider invoices. Monthly counters reset at midnight UTC on the first.")

    def next_actions(self, grant):
        name, status = grant["name"], grant["status"]
        if status == "closed":
            return []
        if status in {"activating", "revoking"} or (expired(grant) and status != "revoked"):
            return [dict(surface="cli", action="revoke", argv=["revoke", name],
                         instruction="Resolve any interrupted key creation before issuing a replacement grant.")]
        if status == "revoked":
            return [dict(surface="cli", action="close", argv=["close", name])]
        if status == "setup":
            return [dict(surface="cli", action="activate", argv=["activate", name, "--key-file", "PRIVATE_KEY_FILE"],
                         instruction="Set OPENROUTER_MANAGEMENT_KEY to a Read/write management key, preferably "
                                     "workspace-scoped. Choose a new key file outside every Git worktree.")]
        return [dict(surface="cli", action="check_usage", argv=["usage", name]),
                dict(surface="operator", action="deliver_key_out_of_band",
                     instruction="Deliver the private key file through an authorized private channel. "
                                 "Do not invite the recipient to the organization or share the management key."),
                dict(surface="scheduler", action="ensure_expiry_runner", argv=["expire", "--apply"],
                     instruction="Native key expiry ends access; daily expiry runs also disable the expired key.")]

    def message(self, grant):
        if grant["status"] != "active":
            raise GrantError("Recipient instructions are available only for an active grant.")
        return (f"Your OpenRouter inference grant allows ${grant['monthly_usd']} per UTC calendar month and expires "
                f"at {grant['until']} 00:00 Pacific. Your key is delivered separately through a private channel. "
                "Use it as OPENROUTER_API_KEY with https://openrouter.ai/api/v1. Keep it private; it is an inference "
                "key, not a management key. The monthly allowance resets on the first at midnight UTC and includes "
                "BYOK inference estimates if applicable. No organization membership is needed.")

    def close(self, args, grant, register):
        if grant["status"] != "revoked":
            raise GrantError("Revoke and verify the key is disabled before closing the grant.")
        register.update(grant, status="closed", closed_at=timestamp())
