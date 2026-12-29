"""Package lists for the tests, in the types core.pacman returns. A list of
names takes one version for all; a mapping gives each its own."""

from collections.abc import Collection, Mapping
from types import SimpleNamespace

from core.pacman import Repositories, RepositoryPackage


def installed_list(packages: Collection[str] = (), version="1-1") -> dict[str, str]:
    if isinstance(packages, Mapping):
        return dict(packages)
    return dict.fromkeys(packages, version)


def repository_list(
    packages: Collection[str] = (), version="2-1", errors=()
) -> Repositories:
    versions = installed_list(packages, version)
    offered = {
        name: RepositoryPackage(offered_version, "extra")
        for name, offered_version in versions.items()
    }
    return Repositories(offered, list(errors))


def package_lists(installed=(), offered=(), errors=()):
    """Stands in for core.pacman.PackageLists."""
    return SimpleNamespace(
        installed=lambda: installed_list(installed),
        repositories=lambda: repository_list(offered, errors=errors),
        refresh=lambda: None,
    )
