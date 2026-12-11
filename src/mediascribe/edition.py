"""Edition gating for MediaScribe (Core MIT by default; Pro enabled only when pro-kit.json + batch.py exist)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

VALID_EDITIONS = ("core", "pro")


def _find_pro_kit_marker() -> Path | None:
    """Search common locations for pro-kit.json (cwd, package parent, env override)."""
    env_marker = os.environ.get("MEDIASCRIBE_PRO_KIT_PATH")
    candidates: list[Path] = []
    if env_marker:
        candidates.append(Path(env_marker))
    candidates.append(Path.cwd() / "pro-kit.json")
    # Also check package root (repo checkout / unzipped kit root)
    pkg_dir = Path(__file__).resolve().parent
    candidates.extend(
        [
            pkg_dir / "pro-kit.json",
            pkg_dir.parent / "pro-kit.json",
            pkg_dir.parent.parent / "pro-kit.json",
        ]
    )
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("edition") == "pro":
                    return path
            except (OSError, json.JSONDecodeError):
                continue
    return None


def has_pro_module() -> bool:
    """Return True if the Pro-only batch module is physically present."""
    return importlib.util.find_spec("mediascribe.batch") is not None


def has_pro_kit() -> bool:
    """Return True if BOTH pro-kit.json marker and mediascribe.batch exist."""
    return has_pro_module() and _find_pro_kit_marker() is not None


def get_edition() -> str:
    """Resolve active edition. Unset MEDIASCRIBE_EDITION strictly defaults to 'core' unless Pro kit is installed and requested.

    Rules:
    - MEDIASCRIBE_EDITION=core -> always 'core' (even inside Pro checkout/kit).
    - MEDIASCRIBE_EDITION=pro  -> 'pro' ONLY if pro-kit.json + batch.py are present; otherwise 'core'.
    - Unset MEDIASCRIBE_EDITION -> 'core' by default (safe-by-default Core MIT behavior).
    """
    raw = os.environ.get("MEDIASCRIBE_EDITION", "").strip().lower()
    if raw == "pro" and has_pro_kit():
        return "pro"
    return "core"


def is_pro_enabled() -> bool:
    return get_edition() == "pro"
