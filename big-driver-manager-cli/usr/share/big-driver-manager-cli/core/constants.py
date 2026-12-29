"""
Big Driver Manager - Constants and Configuration

This module centralizes all application constants, metadata,
and configuration values.
"""

import os

# Application Metadata
APP_NAME = "Big Driver Manager"
APP_ID = "br.com.biglinux.drivermanager"
# The package writes its own version here (pkgbuild/PKGBUILD).
APP_VERSION = "source"
APP_AUTHOR = "BigLinux Team"
APP_WEBSITE = "https://github.com/biglinux/biglinux-driver-manager"


def xdg_directory(variable: str, default: str) -> str:
    """The person's base directory *variable* names, else *default*, which may
    start with "~". The XDG specification has a relative path ignored."""
    path = os.environ.get(variable, "")
    return path if os.path.isabs(path) else os.path.expanduser(default)


# Paths
CONFIG_DIR = os.path.join(
    xdg_directory("XDG_CONFIG_HOME", "~/.config"), "big-driver-manager"
)
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
LOG_DIR = os.path.join(
    xdg_directory("XDG_DATA_HOME", "~/.local/share"), "big-driver-manager", "logs"
)
LOG_FILE = os.path.join(LOG_DIR, "app.log")
