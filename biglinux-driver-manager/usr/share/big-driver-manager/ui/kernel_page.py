"""The kernel page: the kernel in use, Secure Boot, the other kernels installed
and those that can be."""

import re
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core import pamac_window
from core.kernel_install_plan import KernelInstallPlan, plan_kernel_install
from core.kernels import KernelInfo, Kernels, RunningKernel
from gi.repository import Adw, GLib, Gtk

from ui.base_page import BasePage
from ui.dialogs import present_confirmation, present_message
from ui.i18n import _, ngettext
from ui.kernel_types import (
    GROUPS,
    REAL_TIME_GROUP,
    TESTING,
    KernelGroup,
    kernel_group,
    kernel_kinds,
    shown_version,
    version_order,
)
from ui.progress_dialog import ProgressDialog
from ui.secureboot_card import SecureBootCard
from ui.widgets import (
    DESTRUCTIVE,
    ICON_SIZE_HEADER,
    ICON_SIZE_ROW,
    SUGGESTED,
    action_button,
    alert_card,
    badge,
    clear_box,
    heading,
    illustration,
    note,
    package_row,
    section_card,
)


def _news_button(kernel: KernelInfo) -> Gtk.Button | None:
    """What this series of the kernel brought, on kernelnewbies.org."""
    series = re.match(r"\d+\.\d+", kernel["version"])
    if series is None:
        return None
    text = _("What's new in Linux {}").format(series[0])
    button = Gtk.Button(
        icon_name="help-about-symbolic",
        tooltip_text=text,
        valign=Gtk.Align.CENTER,
        css_classes=("flat", "circular"),
    )
    button.update_property([Gtk.AccessibleProperty.LABEL], [text])
    launcher = Gtk.UriLauncher(uri=f"https://kernelnewbies.org/Linux_{series[0]}")
    button.connect(
        "clicked", lambda _button: launcher.launch(button.get_root(), None, None)
    )
    return button


def _kernel_row(kernel: KernelInfo) -> Gtk.Box:
    """What the rows of installed and available kernels share."""
    kinds = kernel_kinds(kernel)
    title = Adw.WrapBox(child_spacing=6, line_spacing=4)
    title.append(Gtk.Label(label=kernel["name"], xalign=0))
    for kind in kinds:
        title.append(badge(kind.badge, kind.badge_style))
    summaries = [kind.summary for kind in kinds] or [_("Latest features & drivers")]
    icon = next(
        (kind.row_icon for kind in reversed(kinds) if kind.row_icon),
        "icon_kernel_row_standard.svg",
    )
    row = package_row(
        illustration(icon, ICON_SIZE_ROW),
        title,
        " · ".join((shown_version(kernel), *summaries)),
    )
    if news := _news_button(kernel):
        row.append(news)
    return row


def _row_note(text: str, tooltip: str) -> Gtk.Label:
    label = badge(text, "dim-label")
    label.set_tooltip_text(tooltip)
    return label


class KernelPage(BasePage):
    def __init__(self, progress_dialog: ProgressDialog) -> None:
        super().__init__(progress_dialog, spacing=20)
        self._pacman = Kernels()
        self._running = ""
        self._kernels: list[KernelInfo] = []
        self._secureboot_card = SecureBootCard(progress_dialog)

    def show_found(
        self, kernels: list[KernelInfo], running: str, repository_errors: list[str]
    ) -> None:
        """*running* names the running kernel's package, and
        *repository_errors* say why the kernels offered are not all there are."""
        self._kernels = sorted(kernels, key=version_order, reverse=True)
        self._running = running
        clear_box(self)
        for kernel in self._kernels:
            if kernel["name"] == running:
                self.append(self._running_card(kernel))
        self.append(self._secureboot_card)
        self._secureboot_card.refresh()

        others = [k for k in self._kernels if k["installed"] and k["name"] != running]
        obsolete = [k for k in others if k.get("obsolete")]
        maintained = [k for k in others if not k.get("obsolete")]
        if obsolete:
            self._append_obsolete(obsolete)
        if maintained:
            card, content = section_card(
                illustration("icon_kernel_installed.svg", ICON_SIZE_HEADER),
                _("Installed Kernels"),
                edge="edge-green",
            )
            for kernel in maintained:
                content.append(self._installed_row(kernel))
            self.append(card)
        if repository_errors:
            self.append(
                alert_card(
                    _(
                        "The kernel list is incomplete: the package repositories "
                        "could not be read."
                    ),
                    "\n".join(repository_errors),
                    Gtk.Button(
                        label=_("Try Again"),
                        action_name="win.detect-again",
                        css_classes=("pill", SUGGESTED),
                    ),
                )
            )
        available = [k for k in self._kernels if not k["installed"]]
        for group in GROUPS:
            if offered := [k for k in available if kernel_group(k) is group]:
                self.append(self._group_card(group, offered))

    def _running_card(self, kernel: KernelInfo) -> Gtk.Box:
        in_use = badge(_("In Use"), "success")
        card, content = section_card(
            illustration("icon_kernel_running.svg", ICON_SIZE_HEADER),
            _("Kernel in use"),
            status=in_use,
        )
        card.add_css_class("hero-card")
        card.add_css_class("hero-blue")
        name = heading("", "title-3")
        name.set_markup(
            f"{GLib.markup_escape_text(kernel['name'])}  "
            f"<small>{GLib.markup_escape_text(shown_version(kernel))}</small>"
        )
        name.set_hexpand(True)
        title = Gtk.Box(spacing=8)
        title.append(name)
        if news := _news_button(kernel):
            title.append(news)
        content.append(title)
        kinds = kernel_kinds(kernel)
        content.append(
            note(
                " · ".join(kind.summary for kind in kinds)
                or _("Latest features & drivers")
            )
        )
        content.append(
            note(
                " ".join(kind.description for kind in kinds)
                or _(
                    "Always up to date with the newest features and hardware support."
                ),
                "caption",
            )
        )
        if kernel.get("obsolete"):
            content.append(note(_("No longer receives security updates"), "warning"))
        return card

    def _append_obsolete(self, kernels: list[KernelInfo]) -> None:
        self.append(heading(_("Obsolete Kernels: Removal Recommended"), "title-4"))
        for kernel in kernels:
            self.append(
                alert_card(
                    f"{kernel['name']} {kernel['version']}",
                    _("No longer receives security updates"),
                    self._removal_button([kernel]),
                )
            )
        if len(kernels) > 1:
            button = Gtk.Button(
                label=_("Remove all obsolete kernels"),
                halign=Gtk.Align.CENTER,
                css_classes=("pill", DESTRUCTIVE),
            )
            button.connect("clicked", self._on_remove, kernels)
            self.append(button)

    def _removal_button(self, kernels: list[KernelInfo]) -> Gtk.Button:
        return action_button(
            _("Remove"),
            _("Remove kernel {}").format(kernels[0]["name"]),
            self._on_remove,
            kernels,
            style=DESTRUCTIVE,
        )

    def _installed_row(self, kernel: KernelInfo) -> Gtk.Box:
        row = _kernel_row(kernel)
        if len(self._backup_kernels()) == 1:
            row.append(
                _row_note(
                    _("Last backup"),
                    _("At least one backup kernel must remain installed"),
                )
            )
        if kernel.get("source") == "manual":
            row.append(
                _row_note(
                    _("Not removable here"),
                    _(
                        "Installed outside the package manager. Remove its files "
                        "from /boot and /usr/lib/modules the same way it was "
                        "installed."
                    ),
                )
            )
        else:
            row.append(self._removal_button([kernel]))
        return row

    def _group_card(self, group: KernelGroup, kernels: list[KernelInfo]) -> Gtk.Box:
        card, content = section_card(
            illustration(group.icon, ICON_SIZE_HEADER),
            group.title,
            group.description,
            group.edge,
        )
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for kernel in kernels:
            row = _kernel_row(kernel)
            row.append(
                action_button(
                    _("Install"),
                    _("Install kernel {}").format(kernel["name"]),
                    self._on_install,
                    kernel["name"],
                    style="" if TESTING in kernel_kinds(kernel) else SUGGESTED,
                )
            )
            rows.append(row)
        if group is REAL_TIME_GROUP:
            # Few people need them, and they are many.
            count = len(kernels)
            content.append(
                Gtk.Expander(
                    label=ngettext(
                        "Show {} available kernel", "Show {} available kernels", count
                    ).format(count),
                    child=rows,
                )
            )
        else:
            content.append(rows)
        return card

    def _on_install(self, button: Gtk.Button, name: str) -> None:
        self.plan_in_background(
            button,
            partial(plan_kernel_install, self._pacman, name),
            self._ask_install,
            lambda error: self._refuse_install(name, str(error)),
        )

    def _refuse_install(self, name: str, reason: str) -> None:
        present_message(self, _("{} can't be installed yet").format(name), reason)

    def _ask_install(self, plan: KernelInstallPlan) -> None:
        if not plan.allowed:
            self._refuse_install(plan.kernel, plan.blocked_reason)
            return
        present_confirmation(
            self,
            _("Install {}").format(plan.kernel),
            "\n\n".join(
                filter(
                    None,
                    (
                        plan.warning,
                        _(
                            "Your current kernel stays installed; you can choose "
                            "between them in the boot menu (GRUB)."
                        ),
                        _("The following packages will be installed:"),
                    ),
                )
            ),
            _("Install"),
            partial(
                self.change_packages,
                _("Installing {}").format(plan.kernel),
                partial(pamac_window.apply, install=plan.packages),
                _("{} was installed.").format(plan.kernel),
                _("{} was not installed.").format(plan.kernel),
                restart=True,
            ),
            packages=plan.packages,
        )

    def _on_remove(self, button: Gtk.Button, kernels: list[KernelInfo]) -> None:
        names = [kernel["name"] for kernel in kernels]
        self.plan_in_background(
            button,
            partial(self._removal_plan, names),
            partial(self._ask_kernel_removal, names),
            lambda error: self._refuse_removal(", ".join(names), str(error)),
        )

    def _removal_plan(self, names: list[str]) -> tuple[list[str], RunningKernel | None]:
        """The packages that go with the kernels, and the running kernel's
        among them."""
        packages: dict[str, None] = {}
        for name in names:
            packages |= dict.fromkeys((name, *self._pacman.installed_modules(name)))
        return list(packages), self._pacman.running_kernel_in(list(packages))

    def _refuse_removal(self, names: str, reason: str) -> None:
        present_message(self, _("{} can't be removed").format(names), reason)

    def _backup_kernels(self) -> set[str]:
        """The installed kernels that can start the computer if the running
        one fails. An obsolete one is listed apart but still starts it."""
        installed = {k["name"] for k in self._kernels if k["installed"]}
        return installed - {self._running}

    def _ask_kernel_removal(
        self, names: list[str], plan: tuple[list[str], RunningKernel | None]
    ) -> None:
        packages, running = plan
        if running is not None:
            self._refuse_removal(running.package, running.refusal)
            return
        body = [_("The following packages will be removed:")]
        if not self._backup_kernels() - set(packages):
            body.insert(
                0,
                ngettext(
                    "This is your last backup kernel. "
                    "If the running kernel fails, you will have no fallback.",
                    "These are your last backup kernels. "
                    "If the running kernel fails, you will have no fallback.",
                    len(names),
                ),
            )
        [name, *others] = names
        if others:
            heading_text, action = _("Remove Obsolete Kernels"), _("Remove All")
            progress = heading_text
            done = _("The obsolete kernels were removed.")
            failed = _("The obsolete kernels were not removed.")
        else:
            heading_text, action = _("Remove {}").format(name), _("Remove")
            progress = _("Removing {}").format(name)
            done = _("{} was removed.").format(name)
            failed = _("{} was not removed.").format(name)
        present_confirmation(
            self,
            heading_text,
            "\n\n".join(body),
            action,
            partial(
                self.change_packages,
                progress,
                partial(self._pacman.remove, packages=packages),
                done,
                failed,
                restart=False,
            ),
            destructive=True,
            packages=packages,
        )
