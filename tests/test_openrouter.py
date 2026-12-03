"""OpenRouter grant lifecycle tests; no account or network is used."""

from copy import deepcopy
from datetime import datetime
import http.client
import io
import json
import os
import stat
from types import SimpleNamespace
import urllib.error

import pytest

from grants import core
from grants.providers import openrouter


SECRET = "sk-or-v1-offline-test-secret"
KEY_HASH = "a" * 64


class Register:
    def __init__(self):
        self.data = {"grants": {}}
        self.snapshots = []

    def save(self):
        self.snapshots.append(deepcopy(self.data))

    def update(self, grant, **values):
        grant.update(values)
        self.save()


class FakeProvider(openrouter.OpenRouterProvider):
    def __init__(self, config=None):
        super().__init__(config or {})
        self.keys = {}
        self.calls = []
        self.after_create_error = None
        self.observer = lambda method, path, payload: None
        self.extra_keys = []
        self.ignore_disable = False

    def _request(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        self.observer(method, path, payload)
        if method == "POST":
            key = dict(payload, hash=KEY_HASH, disabled=False, usage_monthly=3.25,
                       byok_usage_monthly=7.5, limit_remaining=89.25)
            self.keys[KEY_HASH] = key
            if self.after_create_error:
                raise self.after_create_error
            return {"data": deepcopy(key), "key": SECRET}
        if path.startswith("/keys?"):
            params = openrouter.urllib.parse.parse_qs(path.split("?", 1)[1])
            assert params["include_disabled"] == ["true"]
            assert params["include_expired"] == ["true"]
            offset = int(params["offset"][0])
            return {"data": deepcopy((self.extra_keys + list(self.keys.values()))[offset:offset + 100])}
        key = self.keys.get(path.removeprefix("/keys/"))
        if key is None:
            raise core.GrantError("OpenRouter GET failed (HTTP 404); no success was recorded.")
        if method == "PATCH" and not self.ignore_disable:
            key.update(payload)
        return {"data": deepcopy(key)}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("OpenRouter tests must not use the network")

    monkeypatch.setattr(openrouter.urllib.request, "build_opener", forbidden)
    monkeypatch.setenv("OPENROUTER_MANAGEMENT_KEY", "offline-management-key")
    clock = lambda: datetime(2026, 12, 1, 12, tzinfo=core.PACIFIC)
    monkeypatch.setattr(core, "now", clock)
    monkeypatch.setattr(openrouter, "now", clock)


@pytest.fixture
def staged():
    provider, register = FakeProvider(), Register()
    grant = dict(name="alice", provider="openrouter", email="alice@example.com", monthly_usd="100.00",
                 until="2026-12-31", status="setup")
    provider.add(grant, register)
    return provider, register, grant


def activate(staged, path):
    provider, register, grant = staged
    provider.activate(SimpleNamespace(key_file=str(path)), grant, register)


def test_setup_and_cancel_require_no_credentials(staged, monkeypatch):
    provider, register, grant = staged
    monkeypatch.delenv("OPENROUTER_MANAGEMENT_KEY")
    provider.init()
    assert register.data["grants"]["alice"] is grant
    assert "key_name" not in grant
    provider.revoke(grant, register)
    assert grant["status"] == "revoked"
    provider.close(SimpleNamespace(), grant, register)
    assert grant["status"] == "closed"
    assert provider.calls == []


def test_activation_limits_expiry_and_private_secret(staged, tmp_path, capsys):
    provider, register, grant = staged
    path = tmp_path / "alice.key"

    def observer(method, route, payload):
        persisted = register.snapshots[-1]["grants"]["alice"]
        assert persisted["status"] == "activating"
        if method == "POST":
            assert persisted["creation_attempted_at"]
            assert persisted["key_name"] == payload["name"]
            assert "disabled" not in payload
            assert payload["limit"] == 100
            assert payload["limit_reset"] == "monthly"
            assert payload["include_byok_in_limit"] is True
            assert payload["expires_at"] == "2026-12-31T08:00:00Z"
        else:
            assert persisted["key_hash"] == KEY_HASH
            assert path.read_text() == SECRET + "\n"

    provider.observer = observer
    activate(staged, path)
    assert grant["status"] == "active"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert SECRET not in json.dumps(register.snapshots)
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err
    assert SECRET not in provider.message(grant)


def test_native_expiry_accounts_for_daylight_savings(staged, tmp_path):
    provider, _, grant = staged
    grant["until"] = "2027-07-01"
    activate(staged, tmp_path / "summer.key")
    assert provider.keys[KEY_HASH]["expires_at"] == "2027-07-01T07:00:00Z"


@pytest.mark.parametrize("kind", ["existing", "dangling_symlink", "git_directory", "git_worktree_file", "symlink_parent"])
def test_unsafe_key_destination_fails_before_creation(staged, tmp_path, kind):
    provider, _, grant = staged
    path = tmp_path / "private.key"
    if kind == "existing":
        path.write_text("preserve me")
    elif kind == "dangling_symlink":
        path.symlink_to(tmp_path / "missing")
    else:
        repo = tmp_path / "repo"
        repo.mkdir()
        if kind == "git_worktree_file":
            (repo / ".git").write_text("gitdir: /some/repo.git/worktrees/example\n")
        else:
            (repo / ".git").mkdir()
        if kind == "symlink_parent":
            (tmp_path / "shortcut").symlink_to(repo, target_is_directory=True)
            path = tmp_path / "shortcut" / "private.key"
        else:
            path = repo / "private.key"
    with pytest.raises(core.GrantError):
        activate(staged, path)
    assert provider.calls == []
    assert grant["status"] == "setup"
    if kind == "existing":
        assert path.read_text() == "preserve me"


def test_interrupted_create_is_not_retried_and_can_be_reconciled(staged, tmp_path):
    provider, register, grant = staged
    provider.after_create_error = core.GrantError("Timeout; result unknown")
    with pytest.raises(core.GrantError, match="Timeout"):
        activate(staged, tmp_path / "first.key")
    assert grant["status"] == "activating"
    assert not grant["key_hash"]
    with pytest.raises(core.GrantError, match="never retried"):
        activate(staged, tmp_path / "retry.key")
    assert sum(call[0] == "POST" for call in provider.calls) == 1
    provider.extra_keys = [{"name": f"unrelated-{i}", "hash": "b" * 64} for i in range(100)]
    provider.revoke(grant, register)
    assert grant["status"] == "revoked"
    assert provider.keys[KEY_HASH]["disabled"] is True
    assert any("offset=100" in route for _, route, _ in provider.calls)
    assert all(method != "DELETE" for method, _, _ in provider.calls)


def test_failed_secret_write_preserves_hash_for_revoke(staged, tmp_path, monkeypatch):
    provider, register, grant = staged

    def failed_write(path, secret, parent_fd):
        assert register.snapshots[-1]["grants"]["alice"]["key_hash"] == KEY_HASH
        raise core.GrantError("Could not save key")

    monkeypatch.setattr(openrouter, "_write_secret", failed_write)
    with pytest.raises(core.GrantError, match="Could not save"):
        activate(staged, tmp_path / "private.key")
    assert grant["status"] == "activating"
    provider.revoke(grant, register)
    assert grant["status"] == "revoked"


def test_disabled_state_must_be_verified(staged, tmp_path):
    provider, register, grant = staged
    activate(staged, tmp_path / "private.key")
    provider.ignore_disable = True
    with pytest.raises(core.GrantError, match="did not confirm"):
        provider.revoke(grant, register)
    assert grant["status"] == "revoking"
    assert provider.next_actions(grant)[0]["argv"] == ["revoke", "alice"]
    provider.ignore_disable = False
    provider.revoke(grant, register)
    assert provider.next_actions(grant)[0]["argv"] == ["close", "alice"]


@pytest.mark.parametrize("missing", ["hash", "lookup", "duplicate"])
def test_unverifiable_revocation_fails_closed(staged, tmp_path, missing):
    provider, register, grant = staged
    activate(staged, tmp_path / "private.key")
    if missing != "hash":
        grant["key_hash"] = None
    if missing == "duplicate":
        provider.extra_keys = [deepcopy(provider.keys[KEY_HASH])]
    else:
        provider.keys.clear()
    with pytest.raises(core.GrantError):
        provider.revoke(grant, register)
    assert grant["status"] == "revoking"
    assert not any(method == "PATCH" for method, _, _ in provider.calls)


def test_usage_preserves_credit_byok_distinction_and_utc_month(staged, tmp_path, monkeypatch):
    provider, _, grant = staged
    activate(staged, tmp_path / "private.key")
    monkeypatch.setattr(openrouter, "now", lambda: datetime(2026, 11, 30, 17, tzinfo=core.PACIFIC))
    report = provider.usage(grant)
    assert report["month"] == "2026-12"
    assert report["metered_cost"] == "3.25"
    assert report["metered_cost_breakdown"] == {"openrouter_credit_spend": "3.25"}
    assert report["byok_inference_cost_estimate"] == "7.5"
    assert report["limit_remaining_usd"] == 89.25
    assert SECRET not in json.dumps(report)
    provider.calls.clear()
    with pytest.raises(core.GrantError, match="historical"):
        provider.usage(grant, "2026-11")
    assert provider.calls == []


def test_workspace_is_scoped_and_verified(staged, tmp_path):
    provider, _, grant = staged
    provider.config["workspace_id"] = "test-workspace"
    activate(staged, tmp_path / "private.key")
    assert provider.keys[KEY_HASH]["workspace_id"] == "test-workspace"
    provider.keys[KEY_HASH]["workspace_id"] = "different-workspace"
    with pytest.raises(core.GrantError, match="unexpected workspace"):
        provider.usage(grant)


def test_http_transport_is_fixed_origin_timeout_and_sanitized(monkeypatch):
    seen = []

    class Opener:
        def open(self, request, timeout):
            seen.append((request, timeout))
            raise urllib.error.HTTPError(request.full_url, 401, "secret-server-message", {}, io.BytesIO(SECRET.encode()))

    monkeypatch.setattr(openrouter.urllib.request, "build_opener", lambda *handlers: Opener())
    with pytest.raises(core.GrantError) as exc:
        openrouter.OpenRouterProvider({})._request("GET", "/keys")
    assert "HTTP 401" in str(exc.value)
    assert SECRET not in str(exc.value)
    assert "secret-server-message" not in str(exc.value)
    assert seen[0][0].full_url == "https://openrouter.ai/api/v1/keys"
    assert seen[0][1] == 30
    assert openrouter._NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.example") is None


def test_secret_file_race_cannot_overwrite_existing_file(tmp_path):
    path = openrouter._secret_path(tmp_path / "key")
    path.write_text("other content")
    parent_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(core.GrantError):
            openrouter._write_secret(path, SECRET, parent_fd)
    finally:
        os.close(parent_fd)
    assert path.read_text() == "other content"


@pytest.mark.parametrize("status", [400, 401, 403, 422, 429])
def test_rejected_creation_can_be_corrected_and_retried(staged, tmp_path, status):
    provider, _, grant = staged
    original = provider._request
    provider._request = lambda *args: (_ for _ in ()).throw(openrouter._HTTPError("POST", status))
    with pytest.raises(core.GrantError, match=f"HTTP {status}"):
        activate(staged, tmp_path / "first.key")
    assert grant["status"] == "setup"
    assert "creation_attempted_at" not in grant
    assert "key_name" not in grant
    assert "expires_at" not in grant
    provider._request = original
    activate(staged, tmp_path / "second.key")
    assert grant["status"] == "active"


def test_server_error_is_ambiguous_and_not_retried(staged, tmp_path):
    provider, _, grant = staged
    provider.after_create_error = openrouter._HTTPError("POST", 500)
    with pytest.raises(core.GrantError, match="HTTP 500"):
        activate(staged, tmp_path / "first.key")
    with pytest.raises(core.GrantError, match="never retried"):
        activate(staged, tmp_path / "second.key")
    assert grant["status"] == "activating"
    assert sum(call[0] == "POST" for call in provider.calls) == 1


@pytest.mark.parametrize("failure", [
    http.client.IncompleteRead(b"partial private response", 100),
    http.client.BadStatusLine("private malformed response"),
])
def test_http_protocol_failure_preserves_creation_recovery_state(staged, tmp_path, monkeypatch, failure):
    provider, register, grant = staged
    requests = []

    class BrokenResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            raise failure

    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            persisted = register.snapshots[-1]["grants"]["alice"]
            assert persisted["status"] == "activating"
            assert persisted["creation_attempted_at"]
            return BrokenResponse()

    monkeypatch.setattr(openrouter.urllib.request, "build_opener", lambda *handlers: Opener())
    provider._request = openrouter.OpenRouterProvider._request.__get__(provider)
    path = tmp_path / "key"
    with pytest.raises(core.GrantError, match="may have applied") as exc:
        activate(staged, path)
    assert "private" not in str(exc.value)
    assert grant["status"] == "activating"
    assert grant["creation_attempted_at"]
    assert grant["key_name"]
    assert grant["key_hash"] is None
    assert not path.exists()
    assert provider.next_actions(grant)[0]["argv"] == ["revoke", "alice"]
    with pytest.raises(core.GrantError, match="never retried"):
        activate(staged, path)
    assert len(requests) == 1


@pytest.mark.parametrize("expiry", ["2026-12-31T08:00:00.000Z", "2026-12-31T08:00:00+00:00"])
def test_equivalent_native_expiry_formats_are_accepted(staged, tmp_path, expiry):
    provider, _, grant = staged

    def normalize(method, route, payload):
        if method == "GET":
            provider.keys[KEY_HASH]["expires_at"] = expiry

    provider.observer = normalize
    activate(staged, tmp_path / "key")
    assert grant["status"] == "active"


@pytest.mark.parametrize("expiry", [None, "2026-12-31T08:00:00", "2026-12-31T09:00:00Z"])
def test_unverified_native_expiry_never_activates(staged, tmp_path, expiry):
    provider, _, grant = staged

    def change(method, route, payload):
        if method == "GET":
            provider.keys[KEY_HASH]["expires_at"] = expiry

    provider.observer = change
    with pytest.raises(core.GrantError, match="expiry"):
        activate(staged, tmp_path / "key")
    assert grant["status"] == "activating"


def test_parent_directory_replacement_cannot_redirect_secret_into_git(staged, tmp_path):
    provider, _, grant = staged
    directory, renamed, repo = tmp_path / "private", tmp_path / "original", tmp_path / "repo"
    directory.mkdir()
    repo.mkdir()
    (repo / ".git").mkdir()

    def replace_parent(method, route, payload):
        if method == "POST":
            directory.rename(renamed)
            directory.symlink_to(repo, target_is_directory=True)

    provider.observer = replace_parent
    with pytest.raises(core.GrantError, match="Could not save"):
        activate(staged, directory / "secret.key")
    assert not (repo / "secret.key").exists()
    assert not (renamed / "secret.key").exists()
    assert grant["key_hash"] == KEY_HASH
    assert grant["status"] == "activating"


def test_cli_lifecycle_never_returns_or_records_secret(tmp_path, monkeypatch):
    import grants
    from grants import cli

    provider = FakeProvider()
    monkeypatch.setitem(cli.PROVIDERS, "openrouter", lambda config: provider)
    state = tmp_path / "register.json"

    def run(*args):
        result = grants.execute(["--state", str(state), *args])
        assert result["ok"], result
        assert SECRET not in json.dumps(result)
        assert SECRET not in state.read_text()
        return result

    run("init", "--provider", "openrouter")
    run("add", "alice", "--provider", "openrouter", "--email", "alice@example.com",
        "--monthly", "100", "--until", "2026-12-31")
    assert provider.calls == []
    run("activate", "alice", "--key-file", str(tmp_path / "key"))
    run("usage", "alice")
    run("message", "alice")
    run("revoke", "alice")
    run("close", "alice")
