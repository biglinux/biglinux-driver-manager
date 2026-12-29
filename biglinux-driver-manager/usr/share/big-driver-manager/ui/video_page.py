"""The video page: the graphics cards found, the Mesa variants, the NVIDIA
driver and the packages that serve each card."""

from functools import partial

import gi

gi.require_version("Gtk", "4.0")
from core import gpu_drivers, kernel_packages, mesa_variants, pacman, pamac_window
from core.gpu_drivers import VideoDriver
from core.graphics_cards import GraphicsCard
from core.mesa_variants import MesaSwitchPlan
from core.operation import Operation
from core.secureboot import secure_boot_enabled
from gi.repository import GLib, Gtk

from ui.base_page import RESTART_NOTICE, SECURE_BOOT_NOTICE, BasePage
from ui.dialogs import present_confirmation, present_message
from ui.i18n import _
from ui.progress_dialog import ProgressDialog
from ui.video_packages import (
    PURPOSES,
    VARIANT_ICONS,
    VARIANT_TEXTS,
    Purpose,
    VideoPackage,
    VideoSetup,
    visible_variants,
)
from ui.widgets import (
    DESTRUCTIVE,
    ICON_SIZE_HEADER,
    ICON_SIZE_ROW,
    action_button,
    badge,
    clear_box,
    illustration,
    note,
    package_row,
    section_card,
    theme_icon,
)

_DRIVER_NOTES = {
    "video-nvidia": _("Latest NVIDIA driver: best performance and newest features"),
    "video-nvidia-470xx": _("No Wayland support, no longer maintained"),
    "video-virtualmachine": _(
        "Optimized display for virtual machines (VirtualBox, VMware, QEMU/KVM)"
    ),
}


def _markup_note(markup: str) -> Gtk.Label:
    label = note("")
    label.set_markup(markup)
    return label


def _switch_mesa(operation: Operation, plan: MesaSwitchPlan, name: str) -> bool:
    """Pamac's success counts once the plan's Mesa is the one in use, as the
    command line checks it."""
    if not pamac_window.apply(operation, install=plan.install):
        return False
    if mesa_variants.active(pacman.installed_versions()) != plan.driver_id:
        return operation.fail(
            _("{} is not the Mesa in use after the switch.").format(name)
        )
    return True


class VideoPage(BasePage):
    def __init__(self, progress_dialog: ProgressDialog) -> None:
        super().__init__(progress_dialog, spacing=20)
        self._show_all = False
        self._cards: list[GraphicsCard] = []
        self._drivers: list[VideoDriver] = []
        self._setup: VideoSetup | None = None

    def show_found(
        self, cards: list[GraphicsCard], drivers: list[VideoDriver], setup: VideoSetup
    ) -> None:
        self._cards, self._drivers, self._setup = cards, drivers, setup
        self._rebuild(setup)

    def set_show_all(self, show_all: bool) -> None:
        self._show_all = show_all
        if self._setup is not None:
            self._rebuild(self._setup)

    def _rebuild(self, setup: VideoSetup) -> None:
        clear_box(self)
        self.append(self._cards_card(setup))
        self.append(self._mesa_card(setup))
        nvidia = [driver for driver in self._drivers if driver.is_nvidia]
        if nvidia:
            self.append(self._nvidia_card(nvidia, setup))
        for purpose in PURPOSES:
            packages = [
                package
                for package in purpose.packages
                if self._show_all or setup.needs(package)
            ]
            if packages:
                self.append(self._purpose_card(purpose, packages, setup))
        others = [driver for driver in self._drivers if not driver.is_nvidia]
        if others:
            self.append(self._other_drivers_card(others, setup))

    def _cards_card(self, setup: VideoSetup) -> Gtk.Box:
        """The graphics cards and the driver each one uses."""
        card, content = section_card(
            illustration("banner_mesa.svg", ICON_SIZE_HEADER),
            _("Graphics Drivers"),
            edge="edge-blue",
        )
        content.append(
            _markup_note(
                _(
                    "On Linux, graphics drivers for AMD, Intel and NVIDIA (free "
                    "software Nouveau) are built into a single project called "
                    "<b>Mesa</b>. Below you can choose a Mesa variant and manage "
                    "extra packages for gaming, video playback, compute and AI."
                )
            )
        )
        if self._cards:
            lines = [f"<b>{GLib.markup_escape_text(_('Detected graphics cards:'))}</b>"]
            for found in self._cards:
                if found.driver == "nvidia":
                    driver = _("NVIDIA proprietary driver (not Mesa)")
                elif found.driver:
                    driver = _("Mesa driver")
                else:
                    driver = _("No driver in use")
                lines.append(
                    f"<b>{GLib.markup_escape_text(found.name)}</b>: "
                    f"{GLib.markup_escape_text(driver)}"
                )
            names = Gtk.Label(xalign=0, wrap=True)
            names.set_markup("\n".join(lines))
            content.append(names)
        if not any(found.driver == "nvidia" for found in self._cards) and any(
            driver.is_nvidia and driver.compatible for driver in self._drivers
        ):
            content.append(
                _markup_note(
                    _(
                        "Your computer has an <b>NVIDIA</b> graphics card. You can "
                        "install the official proprietary driver for the best "
                        "performance in gaming, AI and professional applications."
                    )
                )
            )
        return card

    def _mesa_card(self, setup: VideoSetup) -> Gtk.Box:
        card, content = section_card(
            theme_icon("bkm-mesa-stable", ICON_SIZE_HEADER),
            _("Mesa Variant"),
            _("Choose the Mesa variant to use. Only one can be active at a time."),
            "edge-blue",
        )
        if setup.nvidia_branch:
            content.append(
                _markup_note(
                    _(
                        "<b>Note:</b> You are using the NVIDIA proprietary driver. "
                        "Mesa is only used for minor tasks in this case. We "
                        "recommend keeping the <b>Stable</b> variant: the others "
                        "will not improve performance and can make the system "
                        "unstable."
                    )
                )
            )
        for variant in visible_variants(setup):
            title, description = VARIANT_TEXTS[variant["id"]]
            package = variant["detect_package"]
            row = package_row(
                illustration(VARIANT_ICONS[variant["id"]], ICON_SIZE_ROW),
                f"{package} - {title}",
                description,
            )
            row.append(
                badge(_("Active"), "success")
                if variant["id"] == setup.mesa_variant
                else action_button(
                    _("Switch"),
                    _("Switch to {}").format(package),
                    self._on_switch_mesa,
                    variant,
                )
            )
            content.append(row)
        return card

    def _on_switch_mesa(self, button: Gtk.Button, variant: dict) -> None:
        name = variant["detect_package"]
        self.plan_in_background(
            button,
            partial(mesa_variants.plan_switch_here, variant),
            partial(self._ask_mesa_switch, name),
            partial(self._mesa_plan_failed, name),
        )

    def _mesa_plan_failed(self, name: str, error: Exception) -> None:
        present_message(
            self,
            _("Change Graphics Driver"),
            _("{} cannot be applied now:").format(name) + f"\n\n{error}",
        )

    def _ask_mesa_switch(self, name: str, plan: MesaSwitchPlan) -> None:
        present_confirmation(
            self,
            _("Change Graphics Driver"),
            "\n\n".join(
                (
                    _("Switch to {}?").format(name),
                    _(
                        "Pamac shows the packages it replaces and asks before "
                        "changing anything."
                    ),
                    RESTART_NOTICE,
                    _("The following packages will be installed:"),
                )
            ),
            _("Switch"),
            partial(
                self.change_packages,
                _("Switching to {}").format(name),
                partial(_switch_mesa, plan=plan, name=name),
                _("Switched to {}.").format(name),
                _("The switch to {} failed.").format(name),
                restart=True,
            ),
            packages=plan.install,
        )

    def _nvidia_card(self, drivers: list[VideoDriver], setup: VideoSetup) -> Gtk.Box:
        """The branch NVIDIA recommends for the card and the one installed, or
        with Show all every branch."""
        card, content = section_card(
            theme_icon("bkm-gpu-driver", ICON_SIZE_HEADER),
            _("NVIDIA Proprietary Driver"),
            _(
                "Official closed-source driver with the best performance "
                "for gaming, AI, and professional workloads."
            )
            if any(driver.compatible for driver in drivers)
            else _("No NVIDIA driver supports this graphics card."),
            "edge-nvidia",
        )
        shown = [
            driver
            for driver in drivers
            if self._show_all or driver.installed or driver.recommended
        ]
        if len(shown) > 1:
            content.append(note(_("Only one version can be active at a time.")))
        installed = next((driver for driver in drivers if driver.installed), None)
        for driver in sorted(shown, key=lambda driver: not driver.compatible):
            content.append(self._driver_row(driver, installed, setup))
        return card

    def _other_drivers_card(
        self, drivers: list[VideoDriver], setup: VideoSetup
    ) -> Gtk.Box:
        card, content = section_card(
            theme_icon("bkm-gpu-detect", ICON_SIZE_HEADER),
            _("Other Drivers"),
            _(
                "Additional drivers for special hardware configurations "
                "like virtual machines."
            ),
        )
        for driver in drivers:
            content.append(self._driver_row(driver, None, setup))
        return card

    def _driver_row(
        self, driver: VideoDriver, replaced: VideoDriver | None, setup: VideoSetup
    ) -> Gtk.Box:
        """*replaced* is the NVIDIA driver that installing this one takes out."""
        name = driver.display_name
        facts = [
            _("Compatible")
            if driver.compatible
            else _("Not compatible with your graphics card"),
            _("Proprietary") if driver.is_nvidia else _("Open Source"),
        ]
        if driver.version:
            facts.insert(0, f"v{driver.version}")
        if driver_note := _DRIVER_NOTES.get(driver.name):
            facts.append(driver_note)
        row = package_row(
            illustration("icon_row_nvidia.svg", ICON_SIZE_ROW), name, " · ".join(facts)
        )
        if driver.installed:
            button = action_button(
                _("Remove"),
                _("Remove {}").format(name),
                self._on_remove_driver,
                driver,
                style=DESTRUCTIVE,
            )
        elif replaced is not None and driver.compatible:
            button = action_button(
                _("Switch"),
                _("Switch from {} to {}").format(replaced.display_name, name),
                self._on_switch_driver,
                driver,
                replaced,
            )
        else:
            button = action_button(
                _("Install"),
                _("Install {}").format(name),
                self._on_install_driver,
                driver,
            )
        if not driver.compatible and not driver.installed:
            # The core refuses a branch that does not drive this card.
            button.set_sensitive(False)
            button.set_tooltip_text(_("Not compatible with your graphics card"))
        elif not driver.installed and not all(map(setup.offers, driver.packages)):
            button.set_label(_("Unavailable"))
            button.set_sensitive(False)
            button.set_tooltip_text(_("Not available in the enabled repositories."))
        row.append(button)
        return row

    def _secure_boot_notes(self, driver: VideoDriver) -> list[str]:
        """The notice, when Secure Boot will block the driver."""
        offered = self._setup.offered if self._setup else None
        blocked = (
            driver.module
            and offered
            and secure_boot_enabled()
            and gpu_drivers.compiles_module(
                driver.module, kernel_packages.installed_kernels(), offered
            )
        )
        return [SECURE_BOOT_NOTICE] if blocked else []

    def _on_install_driver(self, _button: Gtk.Button, driver: VideoDriver) -> None:
        self.ask_install(
            driver.display_name,
            partial(gpu_drivers.install_driver, driver=driver),
            *self._secure_boot_notes(driver),
            restart=True,
        )

    def _on_switch_driver(
        self, _button: Gtk.Button, driver: VideoDriver, replaced: VideoDriver
    ) -> None:
        name = driver.display_name
        present_confirmation(
            self,
            _("Switch NVIDIA Driver"),
            "\n\n".join(
                (
                    _("Switch from {} to {}?").format(replaced.display_name, name),
                    _(
                        "Pamac replaces the current driver in the same transaction "
                        "and asks before applying it."
                    ),
                    RESTART_NOTICE,
                    *self._secure_boot_notes(driver),
                )
            ),
            _("Switch"),
            partial(
                self.change_packages,
                _("Switching to {}").format(name),
                partial(gpu_drivers.install_driver, driver=driver),
                _("Switched to {}.").format(name),
                _("The switch to {} failed.").format(name),
                restart=True,
            ),
        )

    def _on_remove_driver(self, _button: Gtk.Button, driver: VideoDriver) -> None:
        self.ask_removal(
            driver.display_name,
            partial(gpu_drivers.remove_driver, driver=driver),
            restart=True,
        )

    def _purpose_card(
        self, purpose: Purpose, packages: list[VideoPackage], setup: VideoSetup
    ) -> Gtk.Box:
        """The status covers what this computer needs, whatever Show all adds."""
        needed = [p for p in purpose.packages if p.recommended and setup.needs(p)]
        if not needed:
            status = None
        else:
            complete = all(
                setup.includes(p.name) or p.name in setup.installed for p in needed
            )
            text = (
                _("All recommended packages installed")
                if complete
                else _("Some packages not installed")
            )
            status = Gtk.Image(
                icon_name="emblem-ok-symbolic"
                if complete
                else "dialog-warning-symbolic",
                tooltip_text=text,
                css_classes=("success" if complete else "warning",),
            )
            status.update_property([Gtk.AccessibleProperty.LABEL], [text])
        card, content = section_card(
            theme_icon(purpose.icon, ICON_SIZE_HEADER),
            purpose.title,
            purpose.description,
            purpose.edge,
            status,
        )
        for package in packages:
            content.append(self._package_row(package, setup))
        return card

    def _package_row(self, package: VideoPackage, setup: VideoSetup) -> Gtk.Box:
        name, subtitle = package.name, package.description
        included = setup.includes(name)
        if included:
            subtitle += " · " + _("Already included in your Mesa version ({})").format(
                VARIANT_TEXTS[setup.mesa_variant][0]
            )
        row = package_row(illustration(package.icon, ICON_SIZE_ROW), name, subtitle)
        if included:
            row.append(badge(_("Included"), "dim-label"))
        elif name in setup.installed:
            row.append(
                action_button(
                    _("Remove"),
                    _("Remove {}").format(name),
                    lambda _button: self.ask_removal(name),
                    style=DESTRUCTIVE,
                )
            )
        else:
            button = action_button(
                _("Install"),
                _("Install {}").format(name),
                lambda _button: self.ask_install(
                    name,
                    partial(pamac_window.apply, install=[name]),
                    package.description,
                ),
            )
            if not setup.offers(name):
                button.set_label(_("Unavailable"))
                button.set_sensitive(False)
                button.set_tooltip_text(
                    _(
                        "Not available in the enabled repositories. "
                        "32-bit (lib32) packages require the multilib repository."
                    )
                )
            row.append(button)
        return row
