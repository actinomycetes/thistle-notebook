"""Share a crawler sign-in alert between the sync job and the API."""

import os
from pathlib import Path


def crawler_login_marker(base_dir: Path) -> Path:
    state = Path(os.getenv("AUTH_STATE_FILE", str(base_dir / "auth_state.json")))
    return state.with_name(state.name + ".login-required")


def set_crawler_login_required(marker: Path, required: bool) -> None:
    if required:
        marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker.touch(mode=0o600)
    else:
        marker.unlink(missing_ok=True)
