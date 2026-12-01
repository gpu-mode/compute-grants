"""Public agent interface for sponsored compute and LLM grants."""
from .cli import execute, main
from .core import GrantError

__all__ = ["execute", "main", "GrantError"]
