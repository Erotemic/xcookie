"""TOML 1.0 reader shared by configuration and CI planning.

The legacy ``toml`` package is retained for writing only: its reader can
misinterpret multiline arrays of basic strings under dotted keys, such as
those produced by pyproject-fmt for CI commands.
"""
from __future__ import annotations

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib


def loads(text: str) -> dict:
    """Parse TOML without losing dotted keys or multiline values."""
    return tomllib.loads(text)
