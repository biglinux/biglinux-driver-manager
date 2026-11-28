"""Core functionality package for Big Driver Manager application."""

from core.base_manager import BaseManager
from core.constants import (
    APP_ID,
    APP_NAME,
    APP_VERSION,
    CONFIG_DIR,
    SETTINGS_FILE,
)
from core.exceptions import (
    InstallationError,
    KernelManagerError,
    PackageNotFoundError,
    PrivilegeError,
    RemovalError,
)
from core.logging_config import get_logger, init_app_logging, setup_logging

__all__ = [
    "APP_ID",
    "APP_NAME",
    "APP_VERSION",
    "CONFIG_DIR",
    "SETTINGS_FILE",
    "BaseManager",
    "InstallationError",
    "KernelManagerError",
    "PackageNotFoundError",
    "PrivilegeError",
    "RemovalError",
    "get_logger",
    "init_app_logging",
    "setup_logging",
]
