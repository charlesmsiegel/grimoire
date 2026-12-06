"""Select this library's model settings on this device, without creating a file."""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from grimoire.library import DEFAULT_DIRNAME


def default_model_file(library: Path, *, platform: str = sys.platform, environ: Mapping[str, str] | None = None,
                       home: Path | None = None) -> Path | None:
    """``library`` is the resolved location returned by library inspection or the opened store."""
    environ = os.environ if environ is None else environ
    if home is None:
        try:
            home = Path.home()
        except (OSError, RuntimeError, KeyError):
            pass
    if home is not None and not home.is_absolute():
        home = None

    if platform == "darwin":
        directory = home / "Library" / "Application Support" / "GrimoireV2" if home else None
    elif platform == "win32":
        local = Path(environ.get("LOCALAPPDATA", ""))
        directory = local if local.is_absolute() else (home / "AppData" / "Local" if home else None)
    else:
        config = Path(environ.get("XDG_CONFIG_HOME", ""))
        base = config if config.is_absolute() else (home / ".config" if home else None)
        directory = base / "grimoire-v2" if base else None
    if directory is None:
        return None

    if home is not None:
        try:
            if library == (home / DEFAULT_DIRNAME).resolve():
                return directory / "GrimoireV2-model.json"
        except (OSError, RuntimeError):
            pass  # A broken link at the default library need not block a different, open library.
    # The file includes actor-specific agendas and opt-in call budgets as well as the endpoint.
    identity = hashlib.sha256(os.fsencode(os.path.normcase(library))).hexdigest()
    return directory / f"GrimoireV2-model-{identity}.json"
