"""Exercise the operator workflow without connecting to a Modal account."""

from datetime import datetime
import json
from pathlib import Path
import stat

import pytest

import grants
from grants import core
from grants.providers import modal as modal_provider


class FakeModal(modal_provider.Modal):
    """Keep Modal's role verification and cleanup logic, replacing only transport."""

    def __init__(self):
        self.calls = []
        self.environments = {"main": {"alice": "no-access", "bob": "no-access"}}
        self.members = [
            {"email": "alice@example.com", "name": "alice", "role": "Member", "user_id": "us-alice"},
            {"email": "bob@example.com", "name": "bob", "role": "Member", "user_id": "us-bob"},
        ]
        self.workloads = {}
        self.failures = {}
        self.observer = lambda args: None

    def call(self, *args, as_json=False):
        self.calls.append(args)
        self.observer(args)
        if args in self.failures:
            raise self.failures[args]
        if args == ("environment", "list"):
            return [{"name": name} for name in self.environments]
        if args[:2] == ("environment", "create"):
            assert args[3:] == ("--restricted", "--default-role", "no-access")
            self.environments[args[2]] = {"alice": "no-access", "bob": "no-access"}
            return ""
        if args == ("workspace", "members", "list"):
            return self.members
        if args[:3] == ("environment", "roles", "list"):
            return {"users": self.environments[args[3]].copy()}
        if args[:3] == ("environment", "roles", "update"):
            environment, username, _, role = args[3:]
            self.environments[environment][username] = role
            return ""
        if args[:2] == ("app", "list"):
            return [app.copy() for app in self.workloads.get(args[3], [])]
        if args[:2] == ("app", "stop"):
            for apps in self.workloads.values():
                for app in apps:
                    if app["app_id"] == args[2]:
                        app["state"] = "stopped"
            return ""
        if args[:2] == ("container", "list"):
            return []
        if args[:3] == ("environment", "billing", "summary"):
            return {"metered_cost": "3.75", "metered_cost_breakdown": {"gpu": "3.50", "storage": "0.25"}}
        pytest.fail(f"Unexpected Modal command: {args}")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Tests must never invoke subprocesses or a real Modal account")

    monkeypatch.setattr(modal_provider.subprocess, "run", forbidden)
    monkeypatch.setattr(modal_provider.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(core, "now", lambda: datetime(2026, 12, 1, 12, tzinfo=core.PACIFIC))


@pytest.fixture
def backend(monkeypatch):
    fake = FakeModal()
    monkeypatch.setattr(modal_provider, "Modal", lambda config: fake)
    return fake


@pytest.fixture
def state(tmp_path, backend):
    path = tmp_path / "private" / "grants.json"
    assert grants.main(["--state", str(path), "init", "--profile", "grants", "--workspace", "gpu-grants"]) == 0
    return path


def cli(state, *args):
    return grants.main(["--state", str(state), *args])


def read(state, name=None):
    data = json.loads(state.read_text())
    return data["grants"][name] if name else data


def add(state, name="alice"):
    assert cli(state, "add", name, "--email", f"{name}@example.com", "--monthly", "100", "--until", "2026-12-31") == 0


def activate(state, name="alice"):
    return cli(state, "activate", name, "--username", name,
               "--setup-confirmed", "--manager-only-creation-confirmed")


def edit_grant(state, name, **values):
    data = read(state)
    data["grants"][name].update(values)
    state.write_text(json.dumps(data))


def test_create_activate_revoke_close_lifecycle(state, backend, capsys):
    def assert_write_before_remote(args):
        if args[:2] == ("environment", "create"):
            assert read(state, "alice")["status"] == "setup"
        if args[:3] == ("environment", "roles", "update"):
            grant = read(state, "alice")
            assert grant["username"] == "alice"
            assert grant["member_user_id"] == "us-alice"
            assert grant["manager_only_creation_confirmed_at"] == "2026-12-01T12:00:00-08:00"
            assert grant["status"] == ("activating" if args[-1] == "contributor" else "revoking")

    backend.observer = assert_write_before_remote
    add(state)
    assert read(state, "alice")["monthly_usd"] == "100.00"
    assert backend.environments["grant-alice"]["alice"] == "no-access"
    assert activate(state) == 0
    assert read(state, "alice")["status"] == "active"
    assert backend.environments["grant-alice"]["alice"] == "contributor"
    assert cli(state, "message", "alice") == 0
    assert "modal run --env grant-alice app.py" in capsys.readouterr().out
    assert cli(state, "close", "alice", "--storage-reviewed") == 1
    backend.workloads = {
        "grant-alice": [{"app_id": "ap-alice", "state": "deployed"}],
        "main": [{"app_id": "ap-unrelated", "state": "deployed"}],
    }
    assert cli(state, "revoke", "alice") == 0
    assert read(state, "alice")["status"] == "revoked"
    assert backend.environments["grant-alice"]["alice"] == "no-access"
    assert backend.workloads["grant-alice"][0]["state"] == "stopped"
    assert backend.workloads["main"][0]["state"] == "deployed"
    assert cli(state, "close", "alice", "--storage-reviewed") == 0
    assert read(state, "alice")["status"] == "closed"
    assert cli(state, "message", "alice") == 1


def test_activation_requires_setup_confirmation(state, backend, capsys):
    add(state)
    backend.calls.clear()
    assert cli(state, "activate", "alice", "--username", "alice", "--manager-only-creation-confirmed") == 1
    assert "--setup-confirmed" in capsys.readouterr().err
    assert backend.calls == []
    assert read(state, "alice")["status"] == "setup"


def test_setup_confirmation_alone_cannot_activate_without_creation_policy_verification(state, backend, capsys):
    add(state)
    backend.calls.clear()
    previous = state.read_bytes()
    assert cli(state, "activate", "alice", "--username", "alice", "--setup-confirmed") == 1
    assert "--manager-only-creation-confirmed" in capsys.readouterr().err
    assert backend.calls == []
    assert state.read_bytes() == previous
    assert backend.environments["grant-alice"]["alice"] == "no-access"
    assert activate(state) == 0
    assert read(state, "alice")["manager_only_creation_confirmed_at"] == "2026-12-01T12:00:00-08:00"


@pytest.mark.parametrize("members", [
    [],
    [{"email": "different@example.com", "name": "alice", "role": "Member"}],
    [{"email": "alice@example.com", "name": "someone-else", "role": "Member"}],
    [{"email": "alice@example.com", "name": "alice", "role": "Owner"}],
    [{"email": "alice@example.com", "name": "alice", "role": "Manager"}],
    [{"email": "alice@example.com", "name": "alice", "role": "Member"}] * 2,
])
def test_activation_refuses_unmatched_or_privileged_members(state, backend, members):
    add(state)
    backend.members = members
    assert activate(state) == 1
    assert read(state, "alice")["status"] == "setup"
    assert backend.environments["grant-alice"]["alice"] == "no-access"


@pytest.mark.parametrize("other_role", ["contributor", "viewer", None])
def test_activation_requires_verified_no_access_in_every_other_environment(state, backend, other_role):
    add(state)
    backend.environments["another-grant"] = {} if other_role is None else {"alice": other_role}
    assert activate(state) == 1
    assert read(state, "alice")["status"] == "setup"
    assert backend.environments["grant-alice"]["alice"] == "no-access"


def test_existing_environment_is_never_adopted(state, backend):
    backend.environments["grant-alice"] = {"alice": "contributor"}
    assert cli(state, "add", "alice", "--email", "alice@example.com", "--monthly", "100", "--until", "2026-12-31") == 1
    assert read(state)["grants"] == {}
    assert not any(call[:2] == ("environment", "create") for call in backend.calls)


def test_failed_creation_retains_setup_record(state, backend):
    backend.failures[("environment", "create", "grant-alice", "--restricted", "--default-role", "no-access")] = grants.GrantError("connection lost")
    assert cli(state, "add", "alice", "--email", "alice@example.com", "--monthly", "100", "--until", "2026-12-31") == 1
    assert read(state, "alice")["status"] == "setup"
    assert read(state, "alice")["username"] is None


def test_interrupted_activation_is_recoverable_without_changing_recipient(state, backend, monkeypatch):
    add(state)
    real_role = backend.role

    def interrupted(grant, role):
        real_role(grant, role)
        raise KeyboardInterrupt

    monkeypatch.setattr(backend, "role", interrupted)
    with pytest.raises(KeyboardInterrupt):
        activate(state)
    assert read(state, "alice")["status"] == "activating"
    assert read(state, "alice")["username"] == "alice"
    recovery = grants.execute(["--state", str(state), "show", "alice"])
    assert recovery["next_actions"][0]["action"] == "verify_manager_only_environment_creation"
    assert backend.environments["grant-alice"]["alice"] == "contributor"
    assert cli(state, "activate", "alice", "--username", "bob",
               "--setup-confirmed", "--manager-only-creation-confirmed") == 1
    monkeypatch.setattr(backend, "role", real_role)
    assert activate(state) == 0
    assert read(state, "alice")["status"] == "active"


def test_interrupted_revocation_is_retried_even_before_expiry(state, backend, monkeypatch):
    add(state)
    assert activate(state) == 0
    real_stop = backend.stop_apps

    def interrupted(environment):
        raise KeyboardInterrupt

    monkeypatch.setattr(backend, "stop_apps", interrupted)
    with pytest.raises(KeyboardInterrupt):
        cli(state, "revoke", "alice")
    assert read(state, "alice")["status"] == "revoking"
    assert backend.environments["grant-alice"]["alice"] == "no-access"
    monkeypatch.setattr(backend, "stop_apps", real_stop)
    assert cli(state, "expire", "--apply") == 0
    assert read(state, "alice")["status"] == "revoked"


@pytest.mark.parametrize("failed_call", [
    ("environment", "list"),
    ("workspace", "members", "list"),
    ("environment", "roles", "update", "grant-alice", "alice", "--role", "no-access"),
])
def test_revocation_stops_workloads_despite_permission_or_enumeration_failure(state, backend, failed_call):
    add(state)
    assert activate(state) == 0
    backend.workloads["grant-alice"] = [{"app_id": "ap-alice", "state": "deployed"}]
    backend.failures[failed_call] = grants.GrantError("permission service unavailable")
    assert cli(state, "revoke", "alice") == 1
    assert read(state, "alice")["status"] == "revoking"
    assert backend.workloads["grant-alice"][0]["state"] == "stopped"
    backend.failures.clear()
    assert cli(state, "expire", "--apply") == 0
    assert read(state, "alice")["status"] == "revoked"
    assert backend.environments["grant-alice"]["alice"] == "no-access"


def test_revocation_uses_stable_member_id_after_username_change(state, backend):
    add(state)
    assert activate(state) == 0
    backend.members[0]["name"] = "renamed-alice"
    backend.environments["grant-alice"]["renamed-alice"] = backend.environments["grant-alice"].pop("alice")
    assert cli(state, "revoke", "alice") == 0
    assert read(state, "alice")["username"] == "renamed-alice"
    assert read(state, "alice")["member_user_id"] == "us-alice"
    assert backend.environments["grant-alice"]["renamed-alice"] == "no-access"


def test_removed_member_does_not_block_workload_cleanup(state, backend):
    add(state)
    assert activate(state) == 0
    backend.members = [member for member in backend.members if member["user_id"] != "us-alice"]
    backend.workloads["grant-alice"] = [{"app_id": "ap-alice", "state": "deployed"}]
    backend.calls.clear()
    assert cli(state, "revoke", "alice") == 0
    assert read(state, "alice")["status"] == "revoked"
    assert backend.workloads["grant-alice"][0]["state"] == "stopped"
    assert not any(call[:3] == ("environment", "roles", "update") for call in backend.calls)


def test_verified_missing_environment_needs_no_remote_cleanup(state, backend):
    add(state)
    del backend.environments["grant-alice"]
    backend.calls.clear()
    assert cli(state, "revoke", "alice") == 0
    assert read(state, "alice")["status"] == "revoked"
    assert backend.calls == [("environment", "list")]


@pytest.mark.parametrize("instant,until,is_expired", [
    ("2026-12-02T07:59:59+00:00", "2026-12-02", False),
    ("2026-12-02T08:00:00+00:00", "2026-12-02", True),
    ("2026-08-01T06:59:59+00:00", "2026-08-01", False),
    ("2026-08-01T07:00:00+00:00", "2026-08-01", True),
])
def test_expiry_is_exclusive_at_pacific_midnight(monkeypatch, instant, until, is_expired):
    monkeypatch.setattr(core, "now", lambda: datetime.fromisoformat(instant).astimezone(core.PACIFIC))
    assert core.expired({"until": until}) is is_expired


def test_expired_grant_cannot_activate_or_receive_instructions(state, backend):
    add(state)
    edit_grant(state, "alice", until="2026-12-01")
    assert activate(state) == 1
    edit_grant(state, "alice", status="active")
    assert cli(state, "message", "alice") == 1
    assert backend.environments["grant-alice"]["alice"] == "no-access"


def test_expiry_continues_other_grants_when_one_cleanup_fails(state, backend, capsys):
    for name in ("alice", "bob"):
        add(state, name)
        edit_grant(state, name, status="active", username=name, until="2026-12-01")
        backend.environments[f"grant-{name}"][name] = "contributor"
        backend.workloads[f"grant-{name}"] = [{"app_id": f"ap-{name}", "state": "deployed"}]
    backend.failures[("app", "stop", "ap-alice", "--env", "grant-alice", "--yes")] = grants.GrantError("stop failed")
    assert cli(state, "expire", "--apply") == 1
    assert "alice" in capsys.readouterr().err
    assert read(state, "alice")["status"] == "revoking"
    assert read(state, "bob")["status"] == "revoked"
    assert backend.workloads["grant-bob"][0]["state"] == "stopped"
    backend.failures.clear()
    assert cli(state, "expire", "--apply") == 0
    assert read(state, "alice")["status"] == "revoked"


def test_expiry_dry_run_never_initializes_backend_or_changes_register(state, monkeypatch, capsys):
    add(state)
    edit_grant(state, "alice", until="2026-12-01")
    previous = state.read_bytes()

    def forbidden(config):
        pytest.fail("Dry-run must not initialize the backend")

    monkeypatch.setattr(modal_provider, "Modal", forbidden)
    assert cli(state, "expire") == 0
    assert "Would revoke alice" in capsys.readouterr().out
    assert state.read_bytes() == previous


def test_billing_failure_is_reported_not_replaced_with_zero(state, backend, capsys):
    add(state, "alice")
    add(state, "bob")
    capsys.readouterr()
    backend.failures[("environment", "billing", "summary", "grant-alice", "--for", "2026-11")] = grants.GrantError("billing unavailable")
    assert cli(state, "usage", "--month", "2026-11", "--json") == 1
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["ok"] is False
    reports = result["data"]
    assert [report["name"] for report in reports] == ["bob"]
    assert reports[0]["metered_cost"] == "3.75"
    assert reports[0]["metered_cost_breakdown"]["storage"] == "0.25"
    assert "alice: billing unavailable" in result["error"]
    assert output.err == ""


def test_register_cannot_be_rebound_even_with_no_grants(state, monkeypatch):
    previous = state.read_bytes()

    def forbidden(config):
        pytest.fail("Rebinding must fail before any backend access")

    monkeypatch.setattr(modal_provider, "Modal", forbidden)
    assert cli(state, "init", "--profile", "other", "--workspace", "other") == 1
    assert state.read_bytes() == previous


def test_atomic_save_failure_preserves_prior_register_and_removes_tempfile(state, monkeypatch):
    previous = state.read_bytes()

    def failed_replace(source, destination):
        assert json.loads(Path(source).read_text())["grants"] == {"new": {"status": "setup"}}
        assert state.read_bytes() == previous
        raise OSError("disk unavailable")

    monkeypatch.setattr(core.os, "replace", failed_replace)
    with core.Register(state).locked() as register:
        register.data["grants"]["new"] = {"status": "setup"}
        with pytest.raises(OSError, match="disk unavailable"):
            register.save()
    assert state.read_bytes() == previous
    assert list(state.parent.glob(".grants-*")) == []
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    with core.Register(state).locked() as register:
        assert register.data["grants"] == {}


def test_unreadable_register_is_not_overwritten(state):
    state.write_text('{"version": 1, "grants":')
    previous = state.read_bytes()
    assert cli(state, "list") == 1
    assert state.read_bytes() == previous


def test_execute_show_returns_actionable_setup_without_printing_or_backend_access(state, backend, capsys):
    add(state)
    capsys.readouterr()
    backend.calls.clear()
    result = grants.execute(["--state", str(state), "show", "alice"])
    assert result["ok"] is True
    assert result["command"] == "show"
    assert result["data"]["status"] == "setup"
    assert result["state_path"] == str(state.resolve())
    actions = {action["action"]: action for action in result["next_actions"]}
    policy = result["next_actions"][0]
    assert policy["action"] == "verify_manager_only_environment_creation"
    assert policy["surface"] == "modal_dashboard_or_support"
    assert policy["workspace"] == "gpu-grants"
    assert "Before inviting recipients" in policy["instruction"]
    budget = actions["set_and_verify_monthly_compute_budget"]
    assert budget["surface"] == "modal_dashboard"
    assert (budget["workspace"], budget["environment"], budget["monthly_usd"]) == ("gpu-grants", "grant-alice", "100.00")
    assert actions["invite_and_verify_member"]["email"] == "alice@example.com"
    assert actions["invite_and_verify_member"]["role"] == "Member"
    assert "--setup-confirmed" in actions["activate_after_ui_verification"]["argv"]
    assert "--manager-only-creation-confirmed" in actions["activate_after_ui_verification"]["argv"]
    assert backend.calls == []
    assert capsys.readouterr() == ("", "")
    json.dumps(result)


def test_execute_failed_activation_returns_setup_actions_without_printing(state, backend, capsys):
    add(state)
    capsys.readouterr()
    backend.calls.clear()
    result = grants.execute(["--state", str(state), "activate", "alice", "--username", "alice"])
    assert result["ok"] is False
    assert "--setup-confirmed" in result["error"]
    assert result["data"]["status"] == "setup"
    assert any(action["action"] == "set_and_verify_monthly_compute_budget" for action in result["next_actions"])
    assert backend.calls == []
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("arguments", [
    ["unknown-command"],
    ["activate", "alice"],
    ["add", "alice", "--email", "alice@example.com", "--monthly", "NaN", "--until", "2026-12-31"],
])
def test_execute_invalid_arguments_return_structured_errors(state, arguments, capsys):
    capsys.readouterr()
    previous = state.read_bytes()
    result = grants.execute(["--state", str(state), *arguments])
    assert result["ok"] is False
    assert result["error"]
    assert result["next_actions"] == []
    assert state.read_bytes() == previous
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("arguments", [["--json", "show", "alice"], ["show", "alice", "--json"]])
def test_cli_json_envelope_for_global_and_show_flags(state, arguments, capsys):
    add(state)
    capsys.readouterr()
    assert cli(state, *arguments) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["ok"] is True
    assert result["command"] == "show"
    assert result["data"]["name"] == "alice"
    assert result["next_actions"]
    assert output.err == ""


@pytest.mark.parametrize("status,until,expected", [
    ("active", "2026-12-31", {"check_usage", "prepare_recipient_message", "ensure_expiry_runner"}),
    ("active", "2026-12-01", {"revoke"}),
    ("revoking", "2026-12-31", {"revoke"}),
    ("revoked", "2026-12-01", {"review_storage_and_reservations", "close_after_review"}),
    ("closed", "2026-12-01", set()),
])
def test_show_next_actions_follow_lifecycle_and_expiry(state, status, until, expected):
    add(state)
    edit_grant(state, "alice", status=status, until=until,
               manager_only_creation_confirmed_at="2026-12-01T12:00:00-08:00")
    result = grants.execute(["--state", str(state), "show", "alice"])
    assert result["ok"] is True
    assert {action["action"] for action in result["next_actions"]} == expected


def test_legacy_active_grant_requests_creation_policy_verification_without_revoking(state, backend):
    add(state)
    edit_grant(state, "alice", status="active", username="alice")
    backend.environments["grant-alice"]["alice"] = "contributor"
    backend.calls.clear()
    previous = state.read_bytes()
    result = grants.execute(["--state", str(state), "show", "alice"])
    assert result["ok"] is True
    assert result["data"]["status"] == "active"
    assert result["next_actions"][0]["action"] == "verify_manager_only_environment_creation"
    assert result["next_actions"][0]["surface"] == "modal_dashboard_or_support"
    assert {action["action"] for action in result["next_actions"][1:]} == {
        "check_usage", "prepare_recipient_message", "ensure_expiry_runner",
    }
    assert backend.calls == []
    assert backend.environments["grant-alice"]["alice"] == "contributor"
    assert state.read_bytes() == previous


def test_init_instructs_creation_policy_verification_before_recipient_onboarding(tmp_path, backend):
    result = grants.execute(["--state", str(tmp_path / "grants.json"), "init",
                             "--profile", "grants", "--workspace", "gpu-grants"])
    assert result["ok"] is True
    assert len(result["next_actions"]) == 1
    action = result["next_actions"][0]
    assert action["action"] == "verify_manager_only_environment_creation"
    assert action["surface"] == "modal_dashboard_or_support"
    assert action["workspace"] == "gpu-grants"
    assert "Before inviting recipients" in action["instruction"]


@pytest.mark.parametrize("invalid", [{"version": 1}, {"version": 1, "grants": []}, ["bad-register"]])
def test_invalid_register_shape_returns_structured_error_without_overwriting(state, invalid):
    state.write_text(json.dumps(invalid))
    previous = state.read_bytes()
    result = grants.execute(["--state", str(state), "show", "alice"])
    assert result["ok"] is False
    assert "Cannot read" in result["error"]
    assert result["next_actions"] == []
    assert state.read_bytes() == previous


def clear_modal_overrides(monkeypatch):
    for key in core.os.environ:
        if key.startswith(("MODAL_TOKEN_", "MODAL_OAUTH_")) or key in {"MODAL_ACCESS_TOKEN", "MODAL_SERVER_URL"}:
            monkeypatch.delenv(key)


def test_real_modal_rejects_credentials_override_before_starting_subprocess(monkeypatch):
    # The autouse subprocess prohibition remains active for this test.
    monkeypatch.setenv("MODAL_TOKEN_ID", "test-override-never-used")
    with pytest.raises(grants.GrantError, match="MODAL_TOKEN_ID"):
        modal_provider.Modal({"profile": "grants-profile", "workspace": "gpu-grants"})


def test_real_modal_rejects_profile_bound_to_wrong_workspace(monkeypatch):
    clear_modal_overrides(monkeypatch)
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return modal_provider.subprocess.CompletedProcess(
            command, 0,
            stdout=json.dumps([{"name": "grants-profile", "workspace": "production-runners"}]),
            stderr="",
        )

    monkeypatch.setattr(modal_provider.subprocess, "run", fake_run)
    with pytest.raises(grants.GrantError, match="does not authenticate to workspace 'gpu-grants'"):
        modal_provider.Modal({"profile": "grants-profile", "workspace": "gpu-grants"})
    assert len(calls) == 1
    assert calls[0][-3:] == ["profile", "list", "--json"]


def test_real_modal_pins_profile_and_surfaces_invalid_json_and_command_failure(monkeypatch):
    clear_modal_overrides(monkeypatch)
    responses = iter([
        (0, json.dumps([{"name": "grants-profile", "workspace": "gpu-grants"}]), ""),
        (0, '[{"name": "main"}]', ""),
        (0, "not-json", ""),
        (1, "", "permission denied"),
    ])
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        assert command[:5] == [modal_provider.sys.executable, "-m", "modal", "--profile", "grants-profile"]
        assert kwargs["stdin"] == modal_provider.subprocess.DEVNULL
        status, stdout, stderr = next(responses)
        return modal_provider.subprocess.CompletedProcess(command, status, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(modal_provider.subprocess, "run", fake_run)
    modal = modal_provider.Modal({"profile": "grants-profile", "workspace": "gpu-grants"})
    assert modal.call("environment", "list", as_json=True) == [{"name": "main"}]
    with pytest.raises(grants.GrantError, match="invalid JSON; no success was recorded"):
        modal.call("app", "list", as_json=True)
    with pytest.raises(grants.GrantError, match="permission denied"):
        modal.call("environment", "create", "grant-alice")
    assert len(calls) == 4
    assert all(command[-1] == "--json" for command in calls[:3])
