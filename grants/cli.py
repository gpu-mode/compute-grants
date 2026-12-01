"""Track grants with a private JSON register and independent provider adapters."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
import io
import json
from pathlib import Path
import re
import sys

from .core import DEFAULT_STATE, GrantError, Register, end_date, expired, identifier, money, timestamp
from .providers.modal import ModalProvider, creation_policy_action
from .providers.openrouter import OpenRouterProvider


PROVIDERS = {"modal": ModalProvider, "openrouter": OpenRouterProvider}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise GrantError(message)


def provider_name(grant):
    name = grant.get("provider", "modal")
    if name not in PROVIDERS:
        raise GrantError(f"Unknown provider {name!r}; update the library before operating this grant.")
    return name


def provider_config(data, name):
    if name in data.get("providers", {}):
        return data["providers"][name]
    # Version 0.1 registers remain readable, including records without a provider.
    if name == "modal" and "profile" in data and "workspace" in data:
        return {"profile": data["profile"], "workspace": data["workspace"]}
    raise GrantError(f"Initialize this provider with gpu-grants init --provider {name} first.")


def next_actions(grant, data):
    name = provider_name(grant)
    return PROVIDERS[name](provider_config(data, name)).next_actions(grant)


def initialize(args, register):
    name = args.provider
    data = register.data or dict(version=1, providers={}, grants={})
    if name in data.get("providers", {}) or (name == "modal" and "profile" in data):
        raise GrantError(f"Provider {name} already initialized; it cannot be rebound to another workspace/account.")
    if name == "modal":
        if not args.profile or not args.workspace:
            raise GrantError("Modal requires --profile PROFILE --workspace WORKSPACE.")
        config = dict(profile=args.profile, workspace=args.workspace)
    else:
        if args.profile or args.workspace:
            raise GrantError("--profile and --workspace are Modal options; OpenRouter uses OPENROUTER_MANAGEMENT_KEY.")
        config = {}
    PROVIDERS[name](config).init()
    data.setdefault("providers", {})[name] = config
    register.data = data
    register.save()
    print(f"Initialized {name} in {register.path}.")


def add(args, register, provider):
    existing = register.data["grants"]
    if args.name in existing:
        raise GrantError(f"Grant {args.name!r} already exists. Use list or activate; names are not reused.")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", args.email):
        raise GrantError("Provide a valid recipient email address.")
    if any(g["email"].casefold() == args.email.casefold() and provider_name(g) == args.provider
           and g["status"] != "closed" for g in existing.values()):
        raise GrantError("This recipient already has an open grant for this provider. Close it before creating another.")
    grant = dict(name=args.name, email=args.email, provider=args.provider, monthly_usd=args.monthly,
                 until=args.until, project=args.project, status="setup", created_at=timestamp(), updated_at=timestamp())
    provider.add(grant, register)


def list_grants(args, register):
    grants = list(register.data["grants"].values())
    if args.json:
        print(json.dumps(grants, indent=2))
        return
    if not grants:
        print("No grants yet. Run gpu-grants add --help.")
        return
    print("NAME\tPROVIDER\tEMAIL\tUSD/MONTH\tEXPIRES (00:00 PT)\tSTATUS")
    for grant in grants:
        status = grant["status"]
        if expired(grant) and status not in {"revoked", "closed"}:
            status += " / EXPIRY DUE"
        if status == "revoked" and provider_name(grant) == "modal":
            status += " / storage review"
        print(f"{grant['name']}\t{provider_name(grant)}\t{grant['email']}\t{grant['monthly_usd']}\t{grant['until']}\t{status}")


def usage(args, register, provider):
    if args.month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", args.month):
        raise GrantError("Use --month YYYY-MM.")
    grants = [register.grant(args.name)] if args.name else list(register.data["grants"].values())
    reports, errors = [], []
    for grant in grants:
        try:
            reports.append(provider(provider_name(grant)).usage(grant, args.month))
        except GrantError as exc:
            errors.append(f"{grant['name']}: {exc}")
    if args.json:
        print(json.dumps(reports, indent=2))
    else:
        for report in reports:
            print(f"{report['name']} ({report['provider']}): ${report['metered_cost']} metered ({report['month']}); "
                  f"${report['monthly_allowance_usd']}/month allowance")
            for category, amount in report["metered_cost_breakdown"].items():
                if Decimal(amount):
                    print(f"  {category}: ${amount}")
        print("Usage is reported by each provider; metered cost is not a guaranteed remaining allowance.")
    if errors:
        raise GrantError("Some usage reports failed:\n" + "\n".join(errors), data=reports)
    return reports


def parser():
    p = Parser(description=__doc__)
    p.add_argument("--state", type=Path, default=DEFAULT_STATE, help="Private JSON grant register.")
    p.add_argument("--json", dest="json_output", action="store_true", help="Structured results, errors, and next actions.")
    commands = p.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Configure a provider in this register.")
    init.add_argument("--provider", choices=PROVIDERS, default="modal")
    init.add_argument("--profile", type=identifier)
    init.add_argument("--workspace", type=identifier)
    create = commands.add_parser("add", help="Record a grant and prepare provider resources.")
    create.add_argument("name", type=identifier)
    create.add_argument("--provider", choices=PROVIDERS, default="modal")
    create.add_argument("--email", required=True)
    create.add_argument("--monthly", required=True, type=money, help="Monthly allowance in USD.")
    create.add_argument("--until", required=True, type=end_date, help="Exclusive expiry date, midnight Pacific.")
    create.add_argument("--project", default="")
    activation = commands.add_parser("activate", help="Enable a prepared grant with provider-specific checks.")
    activation.add_argument("name")
    activation.add_argument("--username", help="Modal username.")
    activation.add_argument("--setup-confirmed", action="store_true", help="Verify Modal budget, restrictions, and membership.")
    activation.add_argument("--manager-only-creation-confirmed", action="store_true", help="Verify Modal prevents Members creating environments.")
    activation.add_argument("--key-file", type=Path, help="OpenRouter: new private file outside Git for the one-time token.")
    listing = commands.add_parser("list", help="Show locally tracked grants.")
    listing.add_argument("--json", action="store_true")
    show = commands.add_parser("show", help="Show a grant and remaining actions.")
    show.add_argument("name")
    show.add_argument("--json", action="store_true")
    report = commands.add_parser("usage", help="Fetch spending from each grant's provider.")
    report.add_argument("name", nargs="?")
    report.add_argument("--month", help="YYYY-MM; OpenRouter supports only the current UTC month.")
    report.add_argument("--json", action="store_true")
    message = commands.add_parser("message", help="Print recipient instructions, never a secret or outbound message.")
    message.add_argument("name")
    revoke = commands.add_parser("revoke", help="Revoke a grant's access using its provider.")
    revoke.add_argument("name")
    expire = commands.add_parser("expire", help="Preview due grants and incomplete revocations across providers.")
    expire.add_argument("--apply", action="store_true", help="Revoke due grants.")
    close = commands.add_parser("close", help="Close a revoked grant after provider cleanup.")
    close.add_argument("name")
    close.add_argument("--storage-reviewed", action="store_true", help="Required for Modal's retained resources.")
    return p


def run(args, register):
    if args.command == "init":
        initialize(args, register)
        return
    if not register.data:
        raise GrantError("Run gpu-grants init --provider PROVIDER first (Modal also needs --profile and --workspace).")
    instances = {}

    def provider(name):
        if name not in instances:
            instances[name] = PROVIDERS[name](provider_config(register.data, name))
        return instances[name]

    if args.command == "list":
        list_grants(args, register)
    elif args.command == "add":
        add(args, register, provider(args.provider))
    elif args.command == "usage":
        return usage(args, register, provider)
    elif args.command == "expire":
        due = [g for g in register.data["grants"].values()
               if g["status"] == "revoking" or (expired(g) and g["status"] not in {"closed", "revoked"})]
        if not due:
            print("No grants due for revocation.")
            return
        if not args.apply:
            for grant in due:
                print(f"Would revoke {grant['name']} ({provider_name(grant)}).")
            print("Run gpu-grants expire --apply to execute.")
            return
        errors = []
        for grant in due:
            try:
                provider(provider_name(grant)).revoke(grant, register)
            except GrantError as exc:
                errors.append(f"{grant['name']}: {exc}")
        if errors:
            raise GrantError("Some grants still need cleanup; rerun expire --apply:\n" + "\n".join(errors))
    else:
        grant = register.grant(args.name)
        adapter = provider(provider_name(grant))
        if args.command == "show":
            print(json.dumps(dict(grant=grant, next_actions=adapter.next_actions(grant)), indent=2))
        elif args.command == "message":
            if grant["status"] != "active" or expired(grant):
                raise GrantError("Recipient instructions are only available for an active, unexpired grant.")
            print(adapter.message(grant))
        elif args.command == "activate":
            if grant["status"] not in {"setup", "activating"}:
                raise GrantError(f"Cannot activate a grant in state {grant['status']}.")
            if expired(grant):
                raise GrantError("This grant has expired; activation refused.")
            adapter.activate(args, grant, register)
        elif args.command == "revoke":
            adapter.revoke(grant, register)
        elif args.command == "close":
            adapter.close(args, grant, register)


def execute(argv):
    """Execute CLI arguments and return a JSON-serializable result without printing."""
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
            try:
                result["next_actions"] = next_actions(grant, register.data)
            except GrantError as exc:
                result.update(ok=False, error=str(exc))
        elif result["data"] is None:
            result["data"] = register.data
        if args and args.command == "init" and result["ok"]:
            if args.provider == "modal":
                result["next_actions"] = [creation_policy_action(args.workspace)]
            else:
                result["next_actions"] = [dict(surface="configuration", action="configure_openrouter_management_key",
                                               instruction="Set OPENROUTER_MANAGEMENT_KEY to a read/write management key "
                                                           "from the sponsor's OpenRouter workspace before activating grants.")]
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
