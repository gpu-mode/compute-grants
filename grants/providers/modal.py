"""Modal grants use restricted environments and dashboard-managed compute budgets."""

import json
import os
import re
import subprocess
import sys
import time

from grants.core import GrantError, expired, timestamp


class Modal:
    def __init__(self, config):
        self.profile = config["profile"]
        self.workspace = config["workspace"]
        overrides = sorted(k for k in os.environ if k.startswith(("MODAL_TOKEN_", "MODAL_OAUTH_"))
                           or k in {"MODAL_ACCESS_TOKEN", "MODAL_SERVER_URL"})
        if overrides:
            raise GrantError("Unset credential/server overrides before using the saved profile: " + ", ".join(overrides))
        profiles = self.call("profile", "list", as_json=True)
        if not any(p["name"] == self.profile and p["workspace"] == self.workspace for p in profiles):
            raise GrantError(f"Profile {self.profile!r} does not authenticate to workspace {self.workspace!r}.")

    def call(self, *args, as_json=False):
        command = [sys.executable, "-m", "modal", "--profile", self.profile, *args]
        if as_json:
            command.append("--json")
        try:
            result = subprocess.run(command, text=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
        except subprocess.TimeoutExpired:
            raise GrantError(f"Modal timed out during {' '.join(args)}. The operation may have applied; inspect or retry.")
        if result.returncode:
            raise GrantError(f"Modal {' '.join(args)} failed:\n{result.stderr.strip() or result.stdout.strip()}")
        if as_json:
            try:
                return json.loads(result.stdout)
            except ValueError:
                raise GrantError(f"Modal {' '.join(args)} returned invalid JSON; no success was recorded.")
        return result.stdout.strip()

    def roles(self, environment):
        return self.call("environment", "roles", "list", environment, as_json=True)["users"]

    def role(self, grant, role):
        self.call("environment", "roles", "update", grant["environment"], grant["username"], "--role", role)
        if self.roles(grant["environment"]).get(grant["username"]) != role:
            raise GrantError(f"Could not verify {role} access for {grant['username']}; inspect Modal roles.")

    def apps(self, environment):
        return self.call("app", "list", "--env", environment, "--limit", "0", as_json=True)

    def stop_apps(self, environment):
        errors = []
        for app in self.apps(environment):
            if app["state"] != "stopped":
                try:
                    # Only stop IDs from this environment; Modal does not scope ID-based stops.
                    self.call("app", "stop", app["app_id"], "--env", environment, "--yes")
                except GrantError as exc:
                    errors.append(str(exc))
        for attempt in range(3):
            running = [a for a in self.apps(environment) if a["state"] != "stopped"]
            containers = self.call("container", "list", "--env", environment, as_json=True)
            if not running and not containers:
                return
            if attempt < 2:
                time.sleep(2)
        detail = "\n" + "\n".join(errors) if errors else ""
        raise GrantError(f"Cleanup incomplete in {environment}: {len(running)} apps, {len(containers)} containers. "
                         "Retry revoke; inspect remaining workloads in Modal." + detail)


def creation_policy_action(workspace):
    return dict(surface="modal_dashboard_or_support", action="verify_manager_only_environment_creation",
                workspace=workspace,
                instruction="Before inviting recipients, enable and verify manager-only environment creation. "
                            "Members can otherwise create environments outside their grant budget. If no control is "
                            "available, have Modal enable and confirm it. Existing environment roles do not prove this policy.")


class ModalProvider:
    def __init__(self, config):
        self.config = config
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = Modal(self.config)
        return self._client

    def init(self):
        # Validate the saved profile only when explicitly initializing the provider.
        self.client

    def show_setup(self, grant):
        print(f"Grant {grant['name']}: {grant['email']}, ${grant['monthly_usd']}/month, expires {grant['until']} 00:00 Pacific.")
        print(f"In the Modal dashboard, select workspace {self.config['workspace']} → Workspace Management → Environments.")
        print(f"Set {grant['environment']}'s monthly compute budget to ${grant['monthly_usd']}.")
        print("Before inviting anyone, enable and verify manager-only environment creation for this workspace. "
              "If the setting is unavailable, have Modal enable and confirm it.")
        print("Verify every environment (including main) is restricted, with default role No Access.")
        print(f"Invite {grant['email']} as a Member, wait for acceptance, then run:")
        print(f"  gpu-grants activate {grant['name']} --username THEIR_MODAL_USERNAME "
              "--setup-confirmed --manager-only-creation-confirmed")

    def add(self, grant, register):
        environment = "grant-" + grant["name"]
        if any(e["name"] == environment for e in self.client.call("environment", "list", as_json=True)):
            raise GrantError(f"Environment {environment!r} already exists; choose a new grant name. Existing environments are not adopted.")
        grant.update(environment=environment, username=None)
        register.data["grants"][grant["name"]] = grant
        register.save()
        try:
            self.client.call("environment", "create", environment, "--restricted", "--default-role", "no-access")
        except GrantError:
            print("Grant saved in setup. Inspect/create its restricted environment in Modal before activating.", file=sys.stderr)
            raise
        self.show_setup(grant)

    def activate(self, args, grant, register):
        if not args.setup_confirmed:
            self.show_setup(grant)
            raise GrantError("Finish dashboard setup, then pass --setup-confirmed (budget, restrictions, and Member invitation).")
        if not args.manager_only_creation_confirmed:
            raise GrantError("Verify manager-only environment creation is enabled for this workspace before granting access, "
                             "then pass --manager-only-creation-confirmed. If no setting is available, have Modal enable "
                             "and confirm it. This flag records verification; it does not change Modal settings.")
        if not args.username:
            raise GrantError("Modal activation requires --username with the recipient's Modal username.")
        if grant["username"] and grant["username"] != args.username:
            raise GrantError("An activation was already attempted for another username; revoke before creating a new grant.")
        members = self.client.call("workspace", "members", "list", as_json=True)
        matches = [m for m in members if m["email"].casefold() == grant["email"].casefold()]
        if len(matches) != 1 or matches[0]["name"] != args.username or matches[0]["role"].casefold() != "member":
            raise GrantError("Cannot match this email and username to one accepted workspace Member. "
                             "Check modal workspace members list; Owners/Managers cannot receive isolated grants.")
        environments = self.client.call("environment", "list", as_json=True)
        if grant["environment"] not in {e["name"] for e in environments}:
            raise GrantError("Grant environment is missing. Create it restricted with default role no-access first.")
        for environment in environments:
            role = self.client.roles(environment["name"]).get(args.username)
            if environment["name"] != grant["environment"] and role != "no-access":
                raise GrantError(f"Recipient has {role or 'unknown'} access to {environment['name']}. "
                                 "Restrict all environments and remove other grants/group access before activation.")
            if environment["name"] == grant["environment"] and role not in {"no-access", "contributor"}:
                raise GrantError("Cannot verify the recipient's role in the grant environment.")
        register.update(grant, username=args.username, member_user_id=matches[0]["user_id"], status="activating",
                        setup_confirmed_at=timestamp(), manager_only_creation_confirmed_at=timestamp())
        self.client.role(grant, "contributor")
        register.update(grant, status="active", activated_at=timestamp())
        print(f"Activated {grant['name']}. Run gpu-grants message {grant['name']} for the recipient's instructions.")

    def revoke(self, grant, register):
        if grant["status"] == "closed":
            raise GrantError("Grant is closed; no further changes were made.")
        register.update(grant, status="revoking")
        errors = []
        exists = True
        try:
            environments = self.client.call("environment", "list", as_json=True)
            exists = any(e["name"] == grant["environment"] for e in environments)
        except GrantError as exc:
            errors.append(str(exc))
        # Cleanup still runs if permissions fail: neither operation substitutes for the other.
        if exists and grant["username"]:
            try:
                member = None
                if grant.get("member_user_id"):
                    members = self.client.call("workspace", "members", "list", as_json=True)
                    member = next((m for m in members if m["user_id"] == grant["member_user_id"]), None)
                    if member:
                        register.update(grant, username=member["name"])
                # Removed members have no workspace access; older records still need role verification.
                if member or not grant.get("member_user_id"):
                    self.client.role(grant, "no-access")
            except GrantError as exc:
                errors.append(str(exc))
        if exists:
            try:
                self.client.stop_apps(grant["environment"])
            except GrantError as exc:
                errors.append(str(exc))
        if errors:
            raise GrantError("Revocation incomplete; saved as revoking. Retry revoke or expire --apply:\n" + "\n".join(errors))
        register.update(grant, status="revoked", revoked_at=timestamp())
        print(f"Revoked {grant['name']}; no running apps/containers observed. Storage review is still required.")
        print(f"After reviewing retained storage/reservations, run gpu-grants close {grant['name']} --storage-reviewed.")

    def usage(self, grant, month):
        if month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise GrantError("Use --month YYYY-MM.")
        summary = self.client.call("environment", "billing", "summary", grant["environment"],
                                   "--for", month or "this month", as_json=True)
        return dict(name=grant["name"], provider="modal", environment=grant["environment"],
                    monthly_allowance_usd=grant["monthly_usd"], month=month or "this month",
                    fetched_at=timestamp(), **summary)

    def next_actions(self, grant):
        """UI instructions for the calling agent; these actions are never executed here."""
        name, environment, status = grant["name"], grant["environment"], grant["status"]
        workspace = self.config["workspace"]
        if status == "closed":
            return []
        if status == "revoking" or (expired(grant) and status != "revoked"):
            return [dict(surface="cli", action="revoke", argv=["revoke", name])]
        if status == "revoked":
            return [dict(surface="modal_dashboard", action="review_storage_and_reservations",
                         workspace=workspace, environment=environment,
                         instruction="Review retained billable resources; arrange backup/cleanup before marking reviewed."),
                    dict(surface="cli", action="close_after_review", argv=["close", name, "--storage-reviewed"])]
        if status in {"setup", "activating"}:
            return [creation_policy_action(workspace),
                    dict(surface="modal_dashboard", action="verify_restricted_environments", workspace=workspace,
                         instruction="Every environment, including main, must be restricted with default role No Access. "
                                     f"Verify {environment} exists; create it with these settings if creation failed."),
                    dict(surface="modal_dashboard", action="set_and_verify_monthly_compute_budget", workspace=workspace,
                         environment=environment, monthly_usd=grant["monthly_usd"]),
                    dict(surface="modal_dashboard", action="invite_and_verify_member", workspace=workspace,
                         email=grant["email"], role="Member",
                         instruction="Invite only if needed; wait for acceptance and resolve their exact Modal username. "
                                     "Do not assign Owner/Manager or groups granting other access."),
                    dict(surface="cli", action="activate_after_ui_verification",
                         argv=["activate", name, "--username", grant["username"] or "THEIR_MODAL_USERNAME",
                               "--setup-confirmed", "--manager-only-creation-confirmed"])]
        policy_actions = [] if grant.get("manager_only_creation_confirmed_at") else [creation_policy_action(workspace)]
        return policy_actions + [dict(surface="cli", action="check_usage", argv=["usage", name]),
                dict(surface="cli", action="prepare_recipient_message", argv=["message", name]),
                dict(surface="scheduler", action="ensure_expiry_runner", argv=["expire", "--apply"],
                     expires_at=f"{grant['until']}T00:00:00 America/Los_Angeles",
                     instruction="Ensure an external scheduler runs expiry on an always-on host; none is installed by this tool.")]

    def message(self, grant):
        if grant["status"] != "active" or expired(grant):
            raise GrantError("Recipient instructions are only available for an active, unexpired grant.")
        return (f"Your GPU MODE grant provides ${grant['monthly_usd']}/month of Modal compute until "
                f"{grant['until']} at 00:00 Pacific.\nWorkspace: {self.config['workspace']}\n"
                f"Environment: {grant['environment']}\n\n"
                "Authenticate Modal with your own account and select this workspace, then run:\n"
                f"  modal run --env {grant['environment']} app.py\n\n"
                "GPU MODE pays the bill. Contact us for allowance changes. Back up your files before the grant ends.")

    def close(self, args, grant, register):
        if grant["status"] != "revoked":
            raise GrantError("Revoke access and complete workload cleanup before closing a grant.")
        if not args.storage_reviewed:
            raise GrantError("Review retained storage/reservations, then pass --storage-reviewed to close the grant.")
        register.update(grant, status="closed", storage_reviewed_at=timestamp())
        print(f"Closed {grant['name']}. This records your review; it does not delete storage or cancel reservations.")
