"""Provider routing and mixed-register behavior, without account access."""

from datetime import datetime
import json

import pytest

from grants import cli, core
from grants.providers import modal, openrouter


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Orchestration tests must not access accounts")
    monkeypatch.setattr(modal, "Modal", forbidden)
    monkeypatch.setattr(openrouter.OpenRouterProvider, "_request", forbidden)
    monkeypatch.setattr(core, "now", lambda: datetime(2026, 12, 1, 12, tzinfo=core.PACIFIC))


@pytest.fixture
def adapters(monkeypatch):
    calls, failures = [], set()

    def adapter(name):
        class Provider:
            def __init__(self, config):
                calls.append((name, "construct", config.copy()))
            def init(self):
                calls.append((name, "init"))
            def add(self, grant, register):
                register.data["grants"][grant["name"]] = grant
                register.save()
            def activate(self, args, grant, register):
                register.update(grant, status="active")
            def revoke(self, grant, register):
                calls.append((name, "revoke", grant["name"]))
                register.update(grant, status="revoking")
                if (name, "revoke") in failures:
                    raise core.GrantError(name + " unavailable")
                register.update(grant, status="revoked")
            def usage(self, grant, month):
                calls.append((name, "usage", grant["name"]))
                if (name, "usage") in failures:
                    raise core.GrantError(name + " unavailable")
                return dict(name=grant["name"], provider=name, metered_cost="2.50",
                            month=month or "this month", monthly_allowance_usd="100.00",
                            metered_cost_breakdown={"compute": "2.50"})
            def next_actions(self, grant):
                return [{"surface": "cli", "action": name + "_next"}]
            def message(self, grant):
                return name + " recipient instructions"
            def close(self, args, grant, register):
                register.update(grant, status="closed")
        return Provider

    monkeypatch.setattr(cli, "PROVIDERS", {name: adapter(name) for name in ("modal", "openrouter")})
    return calls, failures


def grant(name, **values):
    return dict(name=name, email="alice@example.com", monthly_usd="100.00",
                until="2026-12-31", status="active", environment="grant-" + name, username="alice", **values)


def write_state(path, data):
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def legacy(tmp_path):
    return write_state(tmp_path / "grants.json", dict(version=1, profile="old-profile", workspace="old-workspace",
                                                     grants={"legacy": grant("legacy")}))


def run(path, *args):
    return cli.execute(["--state", str(path), *args])


def test_legacy_root_config_and_untagged_grant_route_to_modal(legacy, adapters):
    calls, _ = adapters
    previous = legacy.read_bytes()
    assert run(legacy, "show", "legacy")["next_actions"] == [{"surface": "cli", "action": "modal_next"}]
    report = run(legacy, "usage", "legacy")
    assert report["ok"] and report["data"][0]["provider"] == "modal"
    assert ("modal", "construct", {"profile": "old-profile", "workspace": "old-workspace"}) in calls
    assert all(call[0] == "modal" for call in calls)
    assert legacy.read_bytes() == previous


def test_openrouter_init_appends_to_legacy_without_credentials_or_rebinding(legacy, monkeypatch):
    monkeypatch.delenv("OPENROUTER_MANAGEMENT_KEY", raising=False)
    before = json.loads(legacy.read_text())
    result = run(legacy, "init", "--provider", "openrouter")
    assert result["ok"]
    after = json.loads(legacy.read_text())
    assert after == {**before, "providers": {"openrouter": {}}}
    assert not run(legacy, "init", "--provider", "modal", "--profile", "new", "--workspace", "new")["ok"]
    assert json.loads(legacy.read_text()) == after


@pytest.mark.parametrize("failed", ["modal", "openrouter"])
@pytest.mark.parametrize("operation", ["revoke", "usage"])
def test_mixed_operations_continue_after_one_provider_fails(tmp_path, adapters, failed, operation):
    calls, failures = adapters
    rows = {name: grant(name, provider=name) for name in ("modal", "openrouter")}
    for row in rows.values():
        row["until"] = "2026-12-01"
    path = write_state(tmp_path / "grants.json", dict(version=1, providers={"modal": {}, "openrouter": {}}, grants=rows))
    failures.add((failed, operation))
    result = run(path, *( ["expire", "--apply"] if operation == "revoke" else ["usage"] ))
    assert not result["ok"] and failed + " unavailable" in result["error"]
    assert {call[0] for call in calls if call[1] == operation} == {"modal", "openrouter"}
    successful = "openrouter" if failed == "modal" else "modal"
    if operation == "revoke":
        saved = json.loads(path.read_text())["grants"]
        assert saved[failed]["status"] == "revoking"
        assert saved[successful]["status"] == "revoked"
    else:
        assert [(report["provider"], report["metered_cost"]) for report in result["data"]] == [(successful, "2.50")]


def test_same_email_is_allowed_across_providers_but_not_within_one(legacy, adapters):
    assert run(legacy, "init", "--provider", "openrouter")["ok"]
    common = ["--email", "ALICE@example.com", "--monthly", "100", "--until", "2026-12-31"]
    assert run(legacy, "add", "llm", "--provider", "openrouter", *common)["ok"]
    for provider in ("modal", "openrouter"):
        result = run(legacy, "add", "duplicate", "--provider", provider, *common)
        assert not result["ok"] and "open grant for this provider" in result["error"]
    assert set(json.loads(legacy.read_text())["grants"]) == {"legacy", "llm"}


def test_openrouter_only_lifecycle_never_constructs_modal(tmp_path, adapters, monkeypatch):
    def forbidden(config):
        pytest.fail("OpenRouter-only commands must not construct a Modal provider")
    monkeypatch.setitem(cli.PROVIDERS, "modal", forbidden)
    path = tmp_path / "grants.json"
    assert run(path, "init", "--provider", "openrouter")["ok"]
    assert run(path, "add", "llm", "--provider", "openrouter", "--email", "alice@example.com",
               "--monthly", "100", "--until", "2026-12-31")["ok"]
    for arguments in [["activate", "llm"], ["show", "llm"], ["message", "llm"], ["usage"],
                      ["list"], ["expire"], ["revoke", "llm"], ["close", "llm"]]:
        assert run(path, *arguments)["ok"], arguments
    data = json.loads(path.read_text())
    assert data["grants"]["llm"]["status"] == "closed"
    assert set(data["providers"]) == {"openrouter"} and "profile" not in data
