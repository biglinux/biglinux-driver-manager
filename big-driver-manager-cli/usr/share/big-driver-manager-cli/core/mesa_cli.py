"""``big-drivers mesa ...``: switch between the Mesa variants.

list   the variants, the one in use marked
plan   the packages switching to a variant hands to Pamac
apply  switch to a variant: ``pamac install`` with those packages

Pamac decides what the new variant replaces, shows it and asks in the
terminal before anything changes (see ``core.mesa_variants``).
"""

from __future__ import annotations

import argparse
import json

from core import mesa_variants, pacman, pamac, privileged, term
from core.i18n import _
from core.mesa_variants import MesaSwitchPlan


def add_parser(verbs: argparse._SubParsersAction) -> None:
    parser = verbs.add_parser(
        "mesa",
        help=_("switch between the Mesa variants (stable, big, tkg, amber)"),
        description=_(
            "Switch the Mesa graphics stack between its variants. Pamac "
            "installs the variant's packages and shows what they replace "
            "before anything changes."
        ),
    )
    actions = parser.add_subparsers(dest="mesa_action", metavar=_("ACTION"))

    listing = actions.add_parser("list", help=_("the variants, the one in use marked"))
    listing.add_argument("--json", action="store_true", help=_("JSON output"))

    plan = actions.add_parser(
        "plan", help=_("show the packages switching would install")
    )
    plan.add_argument("variant", metavar=_("VARIANT"))
    plan.add_argument("--json", action="store_true", help=_("JSON output"))

    apply = actions.add_parser(
        "apply", help=_("switch to a variant, through Pamac (pamac install)")
    )
    apply.add_argument("variant", metavar=_("VARIANT"))
    apply.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help=_("do not ask this program's question; Pamac still asks its own"),
    )


def _list(args: argparse.Namespace) -> int:
    drivers = mesa_variants.with_active(pacman.installed_versions())
    if getattr(args, "json", False):
        term.show(json.dumps(drivers, indent=2))
        return term.EXIT_OK
    rows = [
        [
            "",
            term.style(_("Variant"), "bold", "underline"),
            term.style(_("Package"), "bold", "underline"),
            "",
        ]
    ]
    for driver in drivers:
        active = driver["active"]
        rows.append(
            [
                term.bullet_on() if active else term.bullet_off(),
                term.style(driver["id"], "bold", "green") if active else driver["id"],
                term.dim(driver["detect_package"]),
                term.style(_("in use"), "bold", "green") if active else "",
            ]
        )
    term.show(term.table(rows))
    return term.EXIT_OK


def _describe(plan: MesaSwitchPlan) -> None:
    term.show(term.heading(_("Switch Mesa to {}").format(term.bold(plan.name))))
    sections = (
        (_("Install"), plan.install, "green"),
        (_("Skipped (no 32-bit Mesa installed)"), plan.skipped, "dim"),
    )
    for title, packages, color in sections:
        if packages:
            term.show("  " + term.bold(title + ":"))
            term.show("    " + " ".join(term.style(p, color) for p in packages))
    term.show(
        "  "
        + term.dim(
            _("Pamac shows the packages it replaces and asks before changing anything.")
        )
    )
    term.show()


def _find(variant: str) -> dict | None:
    driver = mesa_variants.find(variant)
    if driver is None:
        term.show_error(_("Driver not found: {}").format(variant))
        term.show(
            "  "
            + term.dim(_("See the variants with: "))
            + term.style("big-drivers mesa list", "cyan")
        )
    return driver


def _plan(args: argparse.Namespace) -> int:
    driver = _find(args.variant)
    if driver is None:
        return term.EXIT_USAGE
    plan = mesa_variants.plan_switch_here(driver)
    if args.json:
        term.show(json.dumps(plan.to_dict(), indent=2))
    else:
        _describe(plan)
    return term.EXIT_OK


def _apply(args: argparse.Namespace) -> int:
    driver = _find(args.variant)
    if driver is None:
        return term.EXIT_USAGE

    plan = mesa_variants.plan_switch_here(driver)
    _describe(plan)
    privileged.refuse_root()
    if not term.confirm(_("Switch Mesa?"), True, args):
        term.show(term.info(_("Nothing was changed.")))
        return term.EXIT_FAILED

    before = pacman.installed_versions()
    code = pamac.run(["install", *plan.install])
    term.show()
    if code != 0:
        pamac.report_failure(
            before,
            _("Switching to {name} failed (Pamac exit code {code}).").format(
                name=plan.name, code=code
            ),
        )
        return term.EXIT_FAILED
    if mesa_variants.active(pacman.installed_versions()) != plan.driver_id:
        term.show_error(
            _("{} is not the Mesa in use after the switch.").format(plan.name)
        )
        return term.EXIT_FAILED
    term.show(term.ok(_("Switched to {}.").format(plan.name)))
    term.show("  " + _("Restart the computer to use it."))
    return term.EXIT_OK


def run(args: argparse.Namespace) -> int:
    action = args.mesa_action or "list"
    if action == "list":
        return _list(args)
    if action == "plan":
        return _plan(args)
    if action == "apply":
        return _apply(args)
    return term.EXIT_USAGE
