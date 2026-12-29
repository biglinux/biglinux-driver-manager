"""What every page shows, asked from the system in one go."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

from core import (
    devices,
    driver_database,
    driver_matching,
    mesa_variants,
    pacman,
)
from core.driver_database import DriverDatabase
from core.driver_matching import Suggestion
from core.gpu_drivers import VideoDriver, get_video_drivers
from core.graphics_cards import GraphicsCard, graphics_cards
from core.kernels import KernelInfo, Kernels
from core.logging_config import get_logger

from ui import video_problem

_logger = get_logger("Detection")


@dataclass
class Detection:
    database: DriverDatabase
    # The drivers of what works without one yet.
    suggestions: list[Suggestion]
    installed: dict[str, str]
    # What the repositories have, None when they were not read whole.
    offered: dict[str, pacman.RepositoryPackage] | None
    sync_age_days: float | None
    wired_links: list[devices.WiredLink]
    cards: list[GraphicsCard]
    video_drivers: list[VideoDriver]
    # The Mesa variant in use, an entry of core.mesa_variants.
    mesa_variant: dict
    # The problem, its title and its explanation.
    video_problem: tuple[str, str, str] | None
    kernels: list[KernelInfo]
    running_kernel: str
    # Why the kernels offered are not all there are.
    repository_errors: list[str]
    # The sidebar pages that did not get their answer.
    failed_pages: set[str]


def _kernels() -> tuple[list[KernelInfo], str, list[str]]:
    kernels = Kernels()
    found = kernels.get_kernels()
    return found, kernels.get_running_kernel_package(), kernels.repository_errors


def detect() -> Detection:
    """Takes seconds: call it off the main loop. Raises when the driver lists,
    the devices or the installed packages cannot be read, as no page has an
    answer then."""
    packages = pacman.shared_lists()
    packages.refresh()
    failed_pages: set[str] = set()

    def answer[T, D](future: Future[T], otherwise: D, pages: set[str]) -> T | D:
        try:
            return future.result()
        except Exception:
            _logger.exception("A detection step failed")
            failed_pages.update(pages)
            return otherwise

    with ThreadPoolExecutor() as pool:
        asked_database = pool.submit(driver_database.load)
        asked_installed = pool.submit(packages.installed)
        asked_repositories = pool.submit(packages.repositories)
        asked_devices = pool.submit(devices.scan_devices)
        asked_firmware = pool.submit(devices.missing_firmware)
        asked_links = pool.submit(devices.wired_links)
        asked_sync_age = pool.submit(pacman.last_sync_age_days)
        asked_cards = pool.submit(graphics_cards)
        asked_drivers = pool.submit(get_video_drivers)
        asked_problem = pool.submit(video_problem.detect)
        asked_kernels = pool.submit(_kernels)

        database = asked_database.result()
        installed = asked_installed.result()
        repositories = answer(asked_repositories, None, set())
        offered = (
            repositories.packages if repositories and not repositories.errors else None
        )
        connected = asked_devices.result()
        missing_firmware = answer(
            asked_firmware, set(), {entry.category for entry in database.firmware}
        )
        driver_matching.mark_entries(
            database, connected, missing_firmware, installed, offered
        )
        kernels, running_kernel, repository_errors = answer(
            asked_kernels, ([], "", []), {"kernel", "installed"}
        )
        return Detection(
            database=database,
            suggestions=driver_matching.suggestions(
                database, connected, missing_firmware, installed
            ),
            installed=installed,
            offered=offered,
            sync_age_days=answer(asked_sync_age, None, set()),
            wired_links=answer(asked_links, [], {"ethernet"}),
            cards=answer(asked_cards, [], {"video"}),
            video_drivers=answer(asked_drivers, [], {"video", "installed"}),
            mesa_variant=mesa_variants.find(mesa_variants.active(installed)),
            video_problem=answer(asked_problem, None, set()),
            kernels=kernels,
            running_kernel=running_kernel,
            repository_errors=repository_errors,
            failed_pages=failed_pages,
        )
