"""Shared grant validation, timestamps, and private JSON storage."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
DEFAULT_STATE = Path.home() / ".local/share/gpu-mode-grants/grants.json"


class GrantError(Exception):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data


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
