"""The interface's log, on the console and in a rotating file. On the command
line the loggers stay silent: what the person needs is on the terminal."""

import logging
import os
import sys

from core.constants import APP_NAME, LOG_DIR, LOG_FILE

FILE_SIZE = 5 * 1024 * 1024
OLD_FILES = 3


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"{APP_NAME}.{name}")


def init_app_logging() -> logging.Logger:
    # Only here: it loads the network modules, which every command would pay for.
    from logging.handlers import RotatingFileHandler

    logger = logging.getLogger(APP_NAME)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logger.addHandler(console)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        log_file = RotatingFileHandler(
            LOG_FILE, maxBytes=FILE_SIZE, backupCount=OLD_FILES, encoding="utf-8"
        )
    except OSError as error:
        logger.warning("Could not create log file: %s", error)
        return logger
    log_file.setFormatter(
        logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - "
            "%(filename)s:%(lineno)d - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(log_file)
    return logger
