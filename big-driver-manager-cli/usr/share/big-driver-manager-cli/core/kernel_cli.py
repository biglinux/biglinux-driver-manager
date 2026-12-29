"""``big-drivers kernel ...``: kernels together with the modules they need.

list      kernels in the repositories, the installed ones marked
install   a kernel, its headers and the modules the running kernel uses
          (NVIDIA, Broadcom Wi-Fi, VirtualBox...), as the interface does
remove    a kernel and its modules, never the running one
obsolete  installed kernels that left the repositories

install and remove refuse what they must before anything runs, ask, and
then hand the packages to ``pamac`` as the calling user.

mhwd-kernel's options keep working: -l, -li, -i NAME, -r NAME.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys

from core import kernel_packages, pacman, pamac, privileged, term
from core.i18n import _
from core.kernel_manager import KernelInfo, KernelManager
from core.privileged import (
    PrivilegedRequestError,
    validate_packages,
)


def add_parser(verbs: argparse._SubParsersAction) -> None:
    parser = verbs.add_parser(
        "kernel",
        help=_("list, install and remove kernels with their modules"),
        description=_(
            "Install and remove kernels together with the modules the running "
            "kernel uses (NVIDIA, Broadcom Wi-Fi, VirtualBox...)."
        ),
    )
    actions = parser.add_subparsers(dest="kernel_action", metavar=_("ACTION"))

    listing = actions.add_parser(
        "list", help=_("kernels in the repositories, the installed ones marked")
    )
    listing.add_argument(
        "--installed", action="store_true", help=_("only the installed kernels")
    )
    listing.add_argument("--json", action="store_true", help=_("JSON output"))

    install = actions.add_parser(
        "install",
        help=_("install a kernel with its headers and modules, through Pamac"),
        description=_(
            "Install a kernel with its headers and the modules the running "
            "kernel uses. After this program's question, pamac install shows "
            "the transaction and asks its own."
        ),
    )
    remove = actions.add_parser(
        "remove",
        help=_("remove a kernel and its modules, through Pamac"),
        description=_(
            "Remove a kernel and its modules, never the running one. After "
            "this program's question, pamac remove shows the transaction and "
            "asks its own."
        ),
    )
    for sub in (install, remove):
        sub.add_argument("name", metavar=_("KERNEL"))
        sub.add_argument(
            "-y",
            "--yes",
            action="store_true",
            help=_("do not ask this program's question; Pamac still asks its own"),
        )

    obsolete = actions.add_parser(
        "obsolete", help=_("installed kernels that left the repositories")
    )
    obsolete.add_argument("--json", action="store_true", help=_("JSON output"))


def from_mhwd_kernel(argv: list[str]) -> list[str]:
    """mhwd-kernel's options, for habit and old scripts."""
    if not argv:
        return argv
    first, rest = argv[0], argv[1:]
    if first in ("-l", "--list"):
        return ["kernel", "list", *rest]
    if first in ("-li", "--listinstalled"):
        return ["kernel", "list", "--installed", *rest]
    if first in ("-i", "--install"):
        if "rmc" in rest:
            term.show(
                term.warn(_("'rmc' is ignored: the running kernel is never removed.")),
                sys.stderr,
            )
        return ["kernel", "install", *(a for a in rest if a != "rmc")]
    if first in ("-r", "--remove"):
        return ["kernel", "remove", *rest]
    return argv


# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# list / obsolete
# --------------------------------------------------------------------------


def kernel_tags(kernel: KernelInfo, running: str) -> list[str]:
    tags = []
    if kernel["name"] == running:
        tags.append(term.style(_("running"), "bold", "green"))
    if kernel.get("big"):
        tags.append(term.style("Big", "bold", "magenta"))
    if kernel.get("lts"):
        tags.append(term.style("LTS", "cyan"))
    if kernel.get("rt"):
        tags.append(term.style(_("real-time"), "yellow"))
    if kernel.get("xanmod"):
        tags.append(term.style("XanMod", "blue"))
    if kernel.get("cachyos"):
        tags.append(term.style("CachyOS", "blue"))
    if kernel.get("opt_level"):
        tags.append(term.style(f"x86-64-v{kernel['opt_level']}", "blue"))
    if kernel.get("obsolete"):
        tags.append(term.style(_("left the repositories"), "bold", "red"))
    if kernel.get("source") == "local":
        tags.append(term.style(_("not from the repositories"), "yellow"))
    elif kernel.get("source") == "manual":
        tags.append(term.style(_("installed without a package"), "yellow"))
    return tags


def _version(kernel: KernelInfo) -> str:
    """The installed version, and the repository's when it is newer."""
    installed = kernel.get("installed_version")
    available = kernel.get("version", "")
    if installed and available and installed != available:
        return f"{installed} {term.style('→ ' + available, 'yellow')}"
    return installed or available


def kernel_rows(kernels: list[KernelInfo], running: str) -> list[list[str]]:
    with_repository = any(k.get("repository") for k in kernels)
    header = [_("Kernel"), _("Version")] + (
        [_("Repository")] if with_repository else []
    )
    rows = [["", *(term.style(h, "bold", "underline") for h in header), ""]]
    for kernel in kernels:
        name = kernel["name"]
        if name == running:
            shown = term.style(name, "bold", "green")
        elif kernel.get("installed"):
            shown = term.bold(name)
        else:
            shown = name
        row = [
            term.bullet_on() if kernel.get("installed") else term.bullet_off(),
            shown,
            _version(kernel),
        ]
        if with_repository:
            row.append(term.dim(kernel.get("repository", "")))
        row.append(term.dim(" · ").join(kernel_tags(kernel, running)))
        rows.append(row)
    return rows


def _json_kernels(kernels: list[KernelInfo], running: str) -> list[dict]:
    return [
        {
            **kernel,
            "version": kernel.get("installed_version") or kernel.get("version", ""),
            "repository_version": kernel.get("version", "")
            if kernel.get("repository")
            else "",
            "installed": bool(kernel.get("installed")),
            "running": kernel["name"] == running,
            "obsolete": bool(kernel.get("obsolete")),
        }
        for kernel in kernels
    ]


def collect_kernels(
    manager: KernelManager, installed_only: bool
) -> tuple[list[KernelInfo], list[KernelInfo], str]:
    """(kernels to show, obsolete ones, running kernel package).

    The repository list already holds the installed kernels it offers, plus
    third-party and hand-made ones; those that left the repositories are
    added back, marked obsolete.
    """
    running = manager.get_running_kernel_package()
    installed = manager.get_installed_kernels()
    available = manager.get_available_kernels()
    obsolete = manager.compute_obsolete_kernels(installed, available, running)
    versions = {k["name"]: k.get("version", "") for k in installed}
    names = {k["name"] for k in available}
    kernels = available + [k for k in obsolete if k["name"] not in names]
    shown = []
    for kernel in kernels:
        if kernel["name"] in versions:
            kernel = {
                **kernel,
                "installed": True,
                "installed_version": versions[kernel["name"]],
            }
        elif installed_only:
            continue
        shown.append(kernel)
    return sorted(shown, key=lambda k: k["name"]), obsolete, running


def _print_repository_errors(manager: KernelManager) -> None:
    for error in manager.repository_errors:
        term.show_error(f"{_('Repository')}: {error}")


def _list(args: argparse.Namespace) -> int:
    manager = KernelManager()
    kernels, obsolete, running = collect_kernels(manager, args.installed)
    _print_repository_errors(manager)

    if args.json:
        term.show(
            json.dumps(
                {
                    "running": platform.release(),
                    "running_package": running,
                    "kernels": _json_kernels(kernels, running),
                },
                indent=2,
            )
        )
        return term.EXIT_OK

    title = _("Installed kernels") if args.installed else _("Kernels")
    term.show(term.heading(title))
    if kernels:
        term.show(term.table(kernel_rows(kernels, running)))
    else:
        term.show("  " + term.dim(_("No kernels found.")))
    term.show()
    term.show(
        term.label(_("Running"), f"{term.bold(running or '?')} ({platform.release()})")
    )
    if not args.installed:
        legend = f"{term.bullet_on()} {_('installed')}   {term.bullet_off()} {_('available')}"
        term.show(term.label(_("Legend"), legend))
    if obsolete:
        term.show()
        names = ", ".join(term.bold(k["name"]) for k in obsolete)
        term.show(term.warn(_("No longer in the repositories: {}").format(names)))
        term.show("  " + term.dim(_("They receive no updates; remove them with:")))
        for kernel in obsolete:
            term.show(
                "    "
                + term.style(f"big-drivers kernel remove {kernel['name']}", "cyan")
            )
    if not args.installed:
        term.show()
        term.show(
            term.dim(_("Install one with: "))
            + term.style("big-drivers kernel install " + _("KERNEL"), "cyan")
        )
    return term.EXIT_OK


def _obsolete(args: argparse.Namespace) -> int:
    manager = KernelManager()
    kernels, obsolete, running = collect_kernels(manager, True)
    if any(k.get("source") == "unknown" for k in kernels):
        # "None is obsolete" would be a guess.
        _print_repository_errors(manager)
        return term.EXIT_FAILED
    if args.json:
        term.show(json.dumps(_json_kernels(obsolete, running), indent=2))
        return term.EXIT_OK
    if not obsolete:
        term.show(
            term.ok(
                _("No obsolete kernels: every installed kernel is in the repositories.")
            )
        )
        return term.EXIT_OK
    term.show(term.heading(_("Kernels that left the repositories")))
    term.show(term.table(kernel_rows(obsolete, running)[1:]))
    term.show()
    term.show("  " + term.dim(_("They receive no updates; remove them with:")))
    for kernel in obsolete:
        term.show(
            "    " + term.style(f"big-drivers kernel remove {kernel['name']}", "cyan")
        )
    return term.EXIT_OK


# --------------------------------------------------------------------------
# install / remove
# --------------------------------------------------------------------------


def package_role(package: str, kernel: str) -> str:
    if package == kernel:
        return _("kernel")
    if package == f"{kernel}-headers":
        return _("headers, to build modules (DKMS)")
    return _("module the running kernel uses")


def _summary(title: str, kernel: KernelInfo, packages: list[str], running: str) -> None:
    term.show(term.heading(title))
    term.show(term.label(_("Kernel"), term.style(kernel["name"], "bold", "cyan")))
    if kernel.get("version"):
        term.show(term.label(_("Version"), kernel["version"]))
    if kernel.get("repository"):
        term.show(term.label(_("Repository"), kernel["repository"]))
    if running:
        term.show(term.label(_("Running"), running))
    term.show()
    term.show("  " + term.bold(_("Packages:")))
    rows = [
        [term.bullet_on(), term.bold(p), term.dim(package_role(p, kernel["name"]))]
        for p in packages
    ]
    term.show(term.table(rows, indent=4))
    term.show()


def _install(args: argparse.Namespace) -> int:
    name = args.name
    try:
        validate_packages([name])
    except PrivilegedRequestError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    manager = KernelManager()
    term.show(
        term.step(_("Looking for {} in the repositories...").format(term.bold(name))),
    )
    available = {
        k["name"]: k for k in manager.get_available_kernels() if k.get("repository")
    }
    kernel = available.get(name)
    if kernel is None and name in kernel_packages.KERNEL_METAPACKAGES:
        # Not in the kernel list; the plan checks that the repositories have it.
        kernel = {"name": name}
    if kernel is None and manager.repository_errors:
        _print_repository_errors(manager)
        return term.EXIT_FAILED
    if kernel is None:
        term.show_error(
            _("{} is not a kernel in the configured repositories.").format(name)
        )
        term.show(
            "  "
            + term.dim(_("See the kernels you can install with: "))
            + term.style("big-drivers kernel list", "cyan")
        )
        return term.EXIT_FAILED

    plan = manager.plan_kernel_install(name)
    if not plan.allowed:
        term.show_error(_("{} cannot be installed now.").format(name))
        for line in plan.blocked_reason.splitlines():
            term.show("  " + line)
        return term.EXIT_FAILED

    installed = pacman.installed_versions()
    packages = [p for p in dict.fromkeys(plan.packages) if p not in installed]
    if not packages and plan.warning:
        term.show(term.warn(plan.warning))
        return term.EXIT_OK
    if not packages:
        term.show(
            term.ok(
                _("{} is already installed, with all its modules.").format(
                    term.bold(name)
                )
            )
        )
        return term.EXIT_OK

    running = manager.get_running_kernel_package()
    _summary(_("Install a kernel"), kernel, packages, running)
    if plan.warning:
        term.show(term.warn(plan.warning))
        term.show()
    privileged.refuse_root()
    if not term.confirm(_("Install these packages?"), True, args):
        term.show(term.info(_("Nothing was changed.")))
        return term.EXIT_FAILED

    code = pamac.run(["install", *packages])
    term.show()
    if code != 0:
        pamac.report_failure(
            installed,
            _("Installing {name} failed (Pamac exit code {code}).").format(
                name=name, code=code
            ),
        )
        return term.EXIT_FAILED
    term.show(term.ok(_("{} installed.").format(term.style(name, "bold", "green"))))
    term.show("  " + _("Restart to use it; the other kernels stay in the boot menu."))
    return term.EXIT_OK


def _remove(args: argparse.Namespace) -> int:
    name = args.name
    try:
        validate_packages([name])
    except PrivilegedRequestError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    manager = KernelManager()
    installed = {k["name"]: k for k in manager.get_installed_kernels()}
    kernel = installed.get(name)
    if kernel is None:
        term.show_error(_("{} is not installed.").format(name))
        return term.EXIT_FAILED
    if kernel.get("source") == "manual":
        term.show_error(
            _("{} was installed without a package; remove its files by hand.").format(
                name
            )
        )
        return term.EXIT_FAILED
    running = manager.get_running_kernel_package()
    packages = list(dict.fromkeys([name, *manager.installed_modules(name)]))
    # By the package that owns the running image as well as by name: the
    # running kernel is never removed, as mhwd-kernel does.
    in_use = manager.running_kernel_in(packages)
    if in_use:
        term.show_error(in_use.refusal)
        return term.EXIT_FAILED
    others = [
        k
        for k in installed.values()
        if k["name"] != name and k.get("source") != "manual"
    ]
    if not others:
        term.show_error(_("{} is the only installed kernel.").format(name))
        return term.EXIT_FAILED

    _summary(_("Remove a kernel"), kernel, packages, running)
    privileged.refuse_root()
    if not term.confirm(_("Remove these packages?"), False, args):
        term.show(term.info(_("Nothing was changed.")))
        return term.EXIT_FAILED

    # A kernel installed as a dependency of a module would go as an orphan.
    before = pacman.installed_versions()
    code = pamac.run(["remove", "--no-orphans", *packages])
    term.show()
    if code != 0:
        pamac.report_failure(
            before,
            _("Removing {name} failed (Pamac exit code {code}).").format(
                name=name, code=code
            ),
        )
        return term.EXIT_FAILED
    term.show(term.ok(_("{} removed.").format(term.bold(name))))
    return term.EXIT_OK


def run(args: argparse.Namespace) -> int:
    action = args.kernel_action or "list"
    if action == "list":
        if not hasattr(args, "installed"):  # plain "big-drivers kernel"
            args.installed, args.json = False, False
        return _list(args)
    if action == "obsolete":
        return _obsolete(args)
    if action == "install":
        return _install(args)
    if action == "remove":
        return _remove(args)
    return term.EXIT_USAGE
