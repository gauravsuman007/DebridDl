import os
from pathlib import Path

data_dir_path = Path(os.environ.get("DATA_DIR", "/data"))


def get_version() -> str:
    from debriddl import __version__

    return f"DebridDl-{__version__}"
