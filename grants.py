"""A single-operator grant register; Modal remains the source of budget enforcement."""

import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import fcntl
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo


PACIFIC = ZoneInfo("America/Los_Angeles")
DEFAULT_STATE = Path.home() / ".local/share/gpu-mode-grants/grants.json"


class GrantError(Exception):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise GrantError(message)


def now():
    return datetime.now(PACIFIC)


def timestamp():
    return now().isoformat(timespec="seconds")


def expired(grant):
    # --until is exclusive: access ends at midnight Pacific on this date.
    return date.fromisoformat(grant["until"]) <= now().date()


def money(value):
    try:
        amount = Decimal(value)
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
            raise InvalidOperation
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Use a positive USD amount with at most two decimal places.")
    return str(amount.quantize(Decimal("0.01")))


def identifier(value):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", value):
        raise argparse.ArgumentTypeError("Use 1–40 lowercase letters, digits, or hyphens; start with a letter.")
    return value


def end_date(value):
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Use an expiry date in YYYY-MM-DD format.")
    if parsed <= now().date():
        raise argparse.ArgumentTypeError("Expiry must be a future date (midnight Pacific).")
    return parsed.isoformat()


class Register:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.data = {}

    @contextmanager
    def locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(self.path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise GrantError("Another gpu-grants command is using this register; retry when it finishes.")
            if self.path.exists():
                try:
                    self.data = json.loads(self.path.read_text())
                    if self.data.get("version") != 1 or not isinstance(self.data.get("grants"), dict):
                        raise ValueError("unsupported format")
                except (ValueError, AttributeError) as exc:
                    raise GrantError(f"Cannot read {self.path}: {exc}. Restore the register from backup.")
            yield self

    def save(self):
        # Persist each transition before the next remote operation; retry after failures.
        fd, path = tempfile.mkstemp(dir=self.path.parent, prefix=".grants-")
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(self.data, out, indent=2)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
            os.replace(path, self.path)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def grant(self, name):
        try:
            return self.data["grants"][name]
        except KeyError:
            raise GrantError(f"Unknown grant {name!r}. Run gpu-grants list.")

    def update(self, grant, **values):
        grant.update(values, updated_at=timestamp())
        self.save()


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


def show_setup(grant, config):
    print(f"Grant {grant['name']}: {grant['email']}, ${grant['monthly_usd']}/month, expires {grant['until']} 00:00 Pacific.")
    print(f"In the Modal dashboard, select workspace {config['workspace']} → Workspace Management → Environments.")
    print(f"Set {grant['environment']}'s monthly compute budget to ${grant['monthly_usd']}.")
    print("Before inviting anyone, enable and verify manager-only environment creation for this workspace. "
          "If the setting is unavailable, have Modal enable and confirm it.")
    print("Verify every environment (including main) is restricted, with default role No Access.")
    print(f"Invite {grant['email']} as a Member, wait for acceptance, then run:")
    print(f"  gpu-grants activate {grant['name']} --username THEIR_MODAL_USERNAME "
          "--setup-confirmed --manager-only-creation-confirmed")


def creation_policy_action(workspace):
    return dict(surface="modal_dashboard_or_support", action="verify_manager_only_environment_creation",
                workspace=workspace,
                instruction="Before inviting recipients, enable and verify manager-only environment creation. "
                            "Members can otherwise create environments outside their grant budget. If no control is "
                            "available, have Modal enable and confirm it. Existing environment roles do not prove this policy.")


def next_actions(grant, config):
    """UI work for the calling agent; these actions are instructions, never executed here."""
    name, environment, status = grant["name"], grant["environment"], grant["status"]
    workspace = config["workspace"]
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


def add(args, register, modal):
    grants = register.data["grants"]
    if args.name in grants:
        raise GrantError(f"Grant {args.name!r} already exists. Use list or activate; names are not reused.")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", args.email):
        raise GrantError("Provide a valid recipient email address.")
    if any(g["email"].casefold() == args.email.casefold() and g["status"] != "closed" for g in grants.values()):
        raise GrantError("This recipient already has an open grant. Close it before creating another.")
    environment = "grant-" + args.name
    if any(e["name"] == environment for e in modal.call("environment", "list", as_json=True)):
        raise GrantError(f"Environment {environment!r} already exists; choose a new grant name. Existing environments are not adopted.")
    grant = dict(name=args.name, email=args.email, monthly_usd=args.monthly, until=args.until,
                 project=args.project, environment=environment, username=None, status="setup",
                 created_at=timestamp(), updated_at=timestamp())
    grants[args.name] = grant
    register.save()
    try:
        modal.call("environment", "create", environment, "--restricted", "--default-role", "no-access")
    except GrantError:
        print("Grant saved in setup. Inspect/create its restricted environment in Modal before activating.", file=sys.stderr)
        raise
    show_setup(grant, register.data)


def activate(args, register, modal):
    grant = register.grant(args.name)
    if grant["status"] not in {"setup", "activating"}:
        raise GrantError(f"Cannot activate a grant in state {grant['status']}.")
    if expired(grant):
        raise GrantError("This grant has expired; activation refused.")
    if not args.setup_confirmed:
        show_setup(grant, register.data)
        raise GrantError("Finish dashboard setup, then pass --setup-confirmed (budget, restrictions, and Member invitation).")
    if not args.manager_only_creation_confirmed:
        raise GrantError("Verify manager-only environment creation is enabled for this workspace before granting access, "
                         "then pass --manager-only-creation-confirmed. If no setting is available, have Modal enable "
                         "and confirm it. This flag records verification; it does not change Modal settings.")
    if grant["username"] and grant["username"] != args.username:
        raise GrantError("An activation was already attempted for another username; revoke before creating a new grant.")
    members = modal.call("workspace", "members", "list", as_json=True)
    matches = [m for m in members if m["email"].casefold() == grant["email"].casefold()]
    if len(matches) != 1 or matches[0]["name"] != args.username or matches[0]["role"].casefold() != "member":
        raise GrantError("Cannot match this email and username to one accepted workspace Member. "
                         "Check modal workspace members list; Owners/Managers cannot receive isolated grants.")
    environments = modal.call("environment", "list", as_json=True)
    if grant["environment"] not in {e["name"] for e in environments}:
        raise GrantError("Grant environment is missing. Create it restricted with default role no-access first.")
    for environment in environments:
        role = modal.roles(environment["name"]).get(args.username)
        if environment["name"] != grant["environment"] and role != "no-access":
            raise GrantError(f"Recipient has {role or 'unknown'} access to {environment['name']}. "
                             "Restrict all environments and remove other grants/group access before activation.")
        if environment["name"] == grant["environment"] and role not in {"no-access", "contributor"}:
            raise GrantError("Cannot verify the recipient's role in the grant environment.")
    register.update(grant, username=args.username, member_user_id=matches[0]["user_id"],
                    status="activating", setup_confirmed_at=timestamp(), manager_only_creation_confirmed_at=timestamp())
    modal.role(grant, "contributor")
    register.update(grant, status="active", activated_at=timestamp())
    print(f"Activated {args.name}. Run gpu-grants message {args.name} for the recipient's instructions.")


def revoke(grant, register, modal):
    if grant["status"] == "closed":
        raise GrantError("Grant is closed; no further changes were made.")
    register.update(grant, status="revoking")
    errors = []
    exists = True
    try:
        environments = modal.call("environment", "list", as_json=True)
        exists = any(e["name"] == grant["environment"] for e in environments)
    except GrantError as exc:
        errors.append(str(exc))
    # Cleanup still runs if permissions fail: neither operation substitutes for the other.
    if exists and grant["username"]:
        try:
            member = None
            if grant.get("member_user_id"):
                members = modal.call("workspace", "members", "list", as_json=True)
                member = next((m for m in members if m["user_id"] == grant["member_user_id"]), None)
                if member:
                    register.update(grant, username=member["name"])
            # A removed member has no workspace access. Older records without an ID
            # must still verify the explicit role rather than assume removal.
            if member or not grant.get("member_user_id"):
                modal.role(grant, "no-access")
        except GrantError as exc:
            errors.append(str(exc))
    if exists:
        try:
            modal.stop_apps(grant["environment"])
        except GrantError as exc:
            errors.append(str(exc))
    if errors:
        raise GrantError("Revocation incomplete; saved as revoking. Retry revoke or expire --apply:\n" + "\n".join(errors))
    register.update(grant, status="revoked", revoked_at=timestamp())
    print(f"Revoked {grant['name']}; no running apps/containers observed. Storage review is still required.")
    print(f"After reviewing retained storage/reservations, run gpu-grants close {grant['name']} --storage-reviewed.")


def list_grants(args, register):
    grants = list(register.data["grants"].values())
    if args.json:
        print(json.dumps(grants, indent=2))
        return
    if not grants:
        print("No grants yet. Run gpu-grants add --help.")
        return
    print("NAME\tEMAIL\tUSD/MONTH\tEXPIRES (00:00 PT)\tSTATUS")
    for grant in grants:
        status = grant["status"]
        if expired(grant) and status not in {"revoked", "closed"}:
            status += " / EXPIRY DUE"
        if status == "revoked":
            status += " / storage review"
        print(f"{grant['name']}\t{grant['email']}\t{grant['monthly_usd']}\t{grant['until']}\t{status}")


def usage(args, register, modal):
    if args.month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", args.month):
        raise GrantError("Use --month YYYY-MM.")
    grants = [register.grant(args.name)] if args.name else list(register.data["grants"].values())
    reports, errors = [], []
    for grant in grants:
        try:
            summary = modal.call("environment", "billing", "summary", grant["environment"],
                                 "--for", args.month or "this month", as_json=True)
            reports.append(dict(name=grant["name"], environment=grant["environment"],
                                monthly_allowance_usd=grant["monthly_usd"], month=args.month or "this month",
                                fetched_at=timestamp(), **summary))
        except GrantError as exc:
            errors.append(f"{grant['name']}: {exc}")
    if args.json:
        print(json.dumps(reports, indent=2))
    else:
        for report in reports:
            print(f"{report['name']}: ${report['metered_cost']} metered ({report['month']}); "
                  f"${report['monthly_allowance_usd']}/month compute allowance")
            for category, amount in report["metered_cost_breakdown"].items():
                if Decimal(amount):
                    print(f"  {category}: ${amount}")
        print("Metered usage is before credits and may include non-compute charges; it is not remaining compute allowance.")
    if errors:
        raise GrantError("Some usage reports failed:\n" + "\n".join(errors), data=reports)
    return reports


def parser():
    p = Parser(description=__doc__)
    p.add_argument("--state", type=Path, default=DEFAULT_STATE, help="Local JSON register (contains recipient emails).")
    p.add_argument("--json", dest="json_output", action="store_true", help="Return structured results, errors, and agent next actions.")
    commands = p.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Bind the register to a dedicated Modal workspace/profile.")
    init.add_argument("--profile", required=True, type=identifier)
    init.add_argument("--workspace", required=True, type=identifier)
    create = commands.add_parser("add", help="Record a grant and create its restricted Modal environment.")
    create.add_argument("name", type=identifier)
    create.add_argument("--email", required=True)
    create.add_argument("--monthly", required=True, type=money, help="Monthly compute allowance in USD.")
    create.add_argument("--until", required=True, type=end_date, help="Expiry date, exclusive, at midnight Pacific.")
    create.add_argument("--project", default="")
    activate_p = commands.add_parser("activate", help="Grant access after dashboard budget/invitation setup.")
    activate_p.add_argument("name")
    activate_p.add_argument("--username", required=True)
    activate_p.add_argument("--setup-confirmed", action="store_true", help="Confirm budget, restricted environments, and accepted Member invite.")
    activate_p.add_argument("--manager-only-creation-confirmed", action="store_true",
                            help="Confirm Modal's workspace policy prevents Members from creating environments; does not set the policy.")
    listing = commands.add_parser("list", help="Show locally tracked grants and overdue cleanup.")
    listing.add_argument("--json", action="store_true")
    show = commands.add_parser("show", help="Show a grant and its remaining CLI/dashboard actions.")
    show.add_argument("name")
    show.add_argument("--json", action="store_true")
    report = commands.add_parser("usage", help="Fetch live Modal metered costs and breakdowns.")
    report.add_argument("name", nargs="?")
    report.add_argument("--month", help="YYYY-MM; default: Modal's current billing month.")
    report.add_argument("--json", action="store_true")
    message = commands.add_parser("message", help="Print recipient instructions; does not send anything.")
    message.add_argument("name")
    revoke_p = commands.add_parser("revoke", help="Revoke access and stop grant apps immediately; retain storage.")
    revoke_p.add_argument("name")
    expire_p = commands.add_parser("expire", help="Preview due expirations and interrupted revocations.")
    expire_p.add_argument("--apply", action="store_true", help="Revoke due grants and stop their apps.")
    close = commands.add_parser("close", help="Record completion of manual storage/reservation review.")
    close.add_argument("name")
    close.add_argument("--storage-reviewed", action="store_true", required=True)
    return p


def run(args, register):
    if args.command == "init":
        if register.data:
            raise GrantError("Register already initialized; it cannot be rebound to another workspace.")
        config = dict(version=1, profile=args.profile, workspace=args.workspace, grants={})
        Modal(config)
        register.data = config
        register.save()
        print(f"Initialized {register.path} for {args.workspace}. Before inviting recipients, verify manager-only "
              "environment creation and keep every environment restricted with default No Access.")
        return
    if not register.data:
        raise GrantError("Run gpu-grants init --profile PROFILE --workspace WORKSPACE first.")
    if args.command == "list":
        list_grants(args, register)
    elif args.command == "show":
        grant = register.grant(args.name)
        print(json.dumps(dict(grant=grant, next_actions=next_actions(grant, register.data)), indent=2))
    elif args.command == "message":
        grant = register.grant(args.name)
        if grant["status"] != "active" or expired(grant):
            raise GrantError("Recipient instructions are only available for an active, unexpired grant.")
        print(f"Your GPU MODE grant provides ${grant['monthly_usd']}/month of Modal compute until "
              f"{grant['until']} at 00:00 Pacific.\nWorkspace: {register.data['workspace']}\n"
              f"Environment: {grant['environment']}\n\n"
              "Authenticate Modal with your own account and select this workspace, then run:\n"
              f"  modal run --env {grant['environment']} app.py\n\n"
              "GPU MODE pays the bill. Contact us for allowance changes. Back up your files before the grant ends.")
    elif args.command == "close":
        grant = register.grant(args.name)
        if grant["status"] != "revoked":
            raise GrantError("Revoke access and complete workload cleanup before closing a grant.")
        register.update(grant, status="closed", storage_reviewed_at=timestamp())
        print(f"Closed {args.name}. This records your review; it does not delete storage or cancel reservations.")
    elif args.command == "expire":
        due = [g for g in register.data["grants"].values()
               if g["status"] == "revoking" or (expired(g) and g["status"] not in {"closed", "revoked"})]
        if not due:
            print("No grants due for revocation.")
            return
        if not args.apply:
            for grant in due:
                print(f"Would revoke {grant['name']} ({grant['environment']}) and stop its apps.")
            print("Run gpu-grants expire --apply to execute.")
            return
        modal, errors = Modal(register.data), []
        for grant in due:
            try:
                revoke(grant, register, modal)
            except GrantError as exc:
                errors.append(f"{grant['name']}: {exc}")
        if errors:
            raise GrantError("Some grants still need cleanup; rerun expire --apply:\n" + "\n".join(errors))
    else:
        modal = Modal(register.data)
        if args.command == "add":
            add(args, register, modal)
        elif args.command == "activate":
            activate(args, register, modal)
        elif args.command == "usage":
            return usage(args, register, modal)
        elif args.command == "revoke":
            revoke(register.grant(args.name), register, modal)


def execute(argv):
    """Agent API: execute CLI arguments and return a JSON-serializable result, without printing.

    Example: execute(["--state", "/private/grants.json", "show", "alice"])
    Remote operations use the saved Modal profile. This does not operate the browser.
    """
    output, diagnostics = io.StringIO(), io.StringIO()
    result = dict(ok=False, command=None, data=None, next_actions=[])
    register = args = None
    with redirect_stdout(output), redirect_stderr(diagnostics):
        try:
            args = parser().parse_args(argv)
            result["command"] = args.command
            with Register(args.state).locked() as register:
                result["data"] = run(args, register)
            result["ok"] = True
        except (GrantError, OSError) as exc:
            result["error"] = str(exc)
            result["data"] = getattr(exc, "data", None)
        except SystemExit as exc:
            # argparse --help exits normally; library callers still receive a result.
            result["ok"] = exc.code == 0
    result["message"] = output.getvalue().strip()
    if diagnostics.getvalue().strip():
        result["diagnostics"] = diagnostics.getvalue().strip()
    if register and register.data:
        result["state_path"] = str(register.path.resolve())
        if args and getattr(args, "name", None) in register.data["grants"]:
            grant = register.data["grants"][args.name]
            if result["data"] is None:
                result["data"] = grant
            result["next_actions"] = next_actions(grant, register.data)
        elif result["data"] is None:
            result["data"] = register.data
        if args and args.command == "init" and result["ok"]:
            result["next_actions"] = [creation_policy_action(register.data["workspace"])]
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    result = execute(argv)
    if "--json" in argv:
        print(json.dumps(result, indent=2))
    else:
        if result["message"]:
            print(result["message"])
        if result.get("diagnostics"):
            print(result["diagnostics"], file=sys.stderr)
        if not result["ok"]:
            print("Error: " + result.get("error", "Command failed."), file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
