"""The video page: the packages each graphics card is offered, the Mesa variants
and the NVIDIA drivers."""

import unittest
from unittest.mock import MagicMock, patch

from core import gpu_drivers, kernel_packages, mesa_variants, pacman
from core.gpu_drivers import VideoDriver
from core.graphics_cards import GraphicsCard
from core.mesa_variants import MesaSwitchPlan
from gi.repository import Gtk
from gi_fakes import shown_alerts
from page_fakes import (
    AMD,
    NVIDIA,
    ProgressSpy,
    RebootRoot,
    action_buttons,
    confirm,
    pamac,
    shown_texts,
)
from ui import mesa_data, mesa_page

STABLE = {"id": "stable", "name": "mesa", "detect_package": "mesa", "active": True}


def intel(generation_name: str) -> GraphicsCard:
    return GraphicsCard("intel", generation_name, "i915")


class TestPackageRules(unittest.TestCase):
    """Home recommends exactly the packages the video page lists for the card.

    Oracles: intel-media-driver is "VAAPI for Broadwell+ iGPUs" and
    libva-intel-driver covers the older Intel GPUs (pacman -Si descriptions);
    libva-nvidia-driver, cuda and opencl-nvidia need the proprietary driver."""

    def recommended(self, vendors, *, proprietary=False, generations=(), offered=None):
        mesa_data._init_purpose_sections()
        generations = frozenset(generations)
        missing, _installed = mesa_data._get_recommendations(
            vendors,
            set(),
            "stable",
            proprietary,
            intel_gens=generations,
            offered=offered,
        )
        listed = {
            package["name"]
            for section in mesa_data._PURPOSE_SECTIONS
            for package in mesa_data._section_packages(
                section, vendors, proprietary, generations, show_all=False
            )
            if package.get("recommend", True)
        }
        names = {package["name"] for package in missing}
        if offered is None:
            # Mesa Stable carries libva-mesa-driver: listed, nothing to install.
            self.assertEqual(names, listed - {"libva-mesa-driver"})
        return names

    def test_each_intel_generation_gets_its_drivers(self):
        # Mesa's Vulkan drivers start at Gen 7 (hasvk: Ivy Bridge to Broadwell;
        # anv: Skylake on); compute-runtime supports Gen 12 on and moved Gen 8
        # to 11 to legacy packages (intel/compute-runtime README).
        old, media = "libva-intel-driver", "intel-media-driver"
        vulkan, compute = "vulkan-intel", "intel-compute-runtime"
        for generations, expected in (
            ({6}, {old}),
            ({7}, {old, vulkan}),
            ({9}, {media, vulkan}),
            ({12}, {media, vulkan, compute}),
            # Haswell graphics beside an Arc card: each needs its own.
            ({7, 12}, {old, media, vulkan, compute}),
            # A card of unknown generation: no rule may hide what it needs.
            ((), {old, media, vulkan, compute}),
        ):
            with self.subTest(generations):
                found = self.recommended({"intel"}, generations=generations)
                self.assertEqual(found & {old, media, vulkan, compute}, expected)

    def test_one_unknown_intel_card_drops_the_rules(self):
        known = [intel("HD Graphics 620"), intel("Iris Xe Graphics"), AMD]
        self.assertEqual(mesa_data._intel_generations(known), {9, 12})
        unknown = [*known, intel("Unknown Graphics Controller")]
        self.assertEqual(mesa_data._intel_generations(unknown), frozenset())

    def test_proprietary_packages_need_their_driver(self):
        proprietary = {"opencl-nvidia", "libva-nvidia-driver"}
        self.assertEqual(
            self.recommended({"nvidia"}, proprietary=True) & proprietary, proprietary
        )
        nouveau = self.recommended({"nvidia"})
        self.assertEqual(nouveau & proprietary, set())
        self.assertIn("vulkan-nouveau", nouveau)

    def test_the_cuda_toolkit_is_listed_for_developers_only(self):
        # libcuda ships with nvidia-utils; cuda is the toolkit (pacman -Si cuda).
        self.assertNotIn("cuda", self.recommended({"nvidia"}, proprietary=True))
        sections = {
            section["icon"]: mesa_data._section_packages(
                section, {"nvidia"}, True, frozenset(), show_all=False
            )
            for section in mesa_data._PURPOSE_SECTIONS
        }
        [toolkit] = sections["bkm-mesa-development"]
        self.assertEqual(toolkit["name"], "cuda")

    def test_only_what_the_repositories_have_is_recommended(self):
        # lib32-* without multilib.
        self.assertEqual(
            self.recommended({"amd"}, offered={"vulkan-radeon"}), {"vulkan-radeon"}
        )


def make_section(**facts):
    section = mesa_page.MesaSection()
    section.progress_dialog = ProgressSpy()
    section.root = RebootRoot()
    section.get_root = lambda: section.root
    section.refresh = MagicMock()
    section.set_refresh_handler(section.refresh)
    defaults = {
        "variants": [STABLE],
        "cards": [AMD],
        "video_drivers": [],
        "installed": {},
        "offered": None,
    }
    section.set_preloaded_data(**defaults | facts)
    return section


class TestCards(unittest.TestCase):
    def test_each_card_names_the_driver_it_uses(self):
        section = make_section(
            cards=[AMD, NVIDIA, GraphicsCard("nvidia", "GA106 [RTX A2000]", None)]
        )
        self.assertEqual(
            section._gpu_info_label.get_text().splitlines()[1:],
            [
                "<b>AMD Radeon 780M</b>: Mesa driver",
                (
                    "<b>NVIDIA GeForce GTX 1660 Ti</b>: "
                    "NVIDIA proprietary driver (not Mesa)"
                ),
                "<b>NVIDIA RTX A2000</b>: No driver in use",
            ],
        )

    def test_nvidia_is_offered_only_to_a_supported_card(self):
        unsupported = "No NVIDIA driver supports this video card."
        for compatible in (True, False):
            driver = VideoDriver(
                "video-nvidia", branch="current", compatible=compatible
            )
            section = make_section(
                cards=[GraphicsCard("nvidia", "GA106 [RTX A2000]", None)],
                video_drivers=[driver],
            )
            with self.subTest(compatible=compatible):
                self.assertEqual(section._nvidia_desc_label.get_visible(), compatible)
                shown = shown_texts(section._vendor_container)
                self.assertEqual(unsupported not in shown, compatible)

    def test_the_proprietary_driver_comes_with_a_note_about_mesa(self):
        for installed, noted in (
            ({"nvidia-580xx-utils": "580.126.18-1"}, True),
            ({"mesa": "26.1-1"}, False),
        ):
            section = make_section(cards=[NVIDIA], installed=installed)
            self.assertEqual(section._mesa_nvidia_note.get_visible(), noted)


class TestPurposeSections(unittest.TestCase):
    def test_show_all_adds_packages_without_asking_pacman(self):
        section = make_section(installed={"mesa": "1", "vulkan-radeon": "1"})
        before = len(section._vendor_container._children)
        with patch("subprocess.run") as run:
            section.set_show_all(True)
        run.assert_not_called()
        self.assertGreater(len(section._vendor_container._children), before)

    def test_what_show_all_adds_is_not_missing(self):
        # With the proprietary driver this computer does not use vulkan-nouveau.
        section = make_section(
            cards=[NVIDIA], installed={"nvidia-utils": "1", "lib32-mesa": "1"}
        )
        gaming = next(
            s for s in mesa_data._PURPOSE_SECTIONS if s["icon"] == "bkm-vulkan"
        )
        for show_all in (False, True):
            section.set_show_all(show_all)
            with (
                self.subTest(show_all=show_all),
                patch.object(mesa_page.Gtk.Image, "new_from_icon_name") as icon,
            ):
                section._build_purpose_section(gaming)
                names = [call.args[0] for call in icon.call_args_list]
                self.assertIn("emblem-ok-symbolic", names)
                self.assertNotIn("dialog-warning-symbolic", names)

    def test_packages_are_installed_and_removed(self):
        for installed, label, asked_for in (
            ({}, "Install", {"install": ["vulkan-radeon"]}),
            ({"vulkan-radeon": "1"}, "Remove", {"remove": ["vulkan-radeon"]}),
        ):
            section = make_section(installed=installed, offered={"vulkan-radeon"})
            [button] = action_buttons(section, label)
            with self.subTest(label), pamac() as asked:
                confirm(button._emit, "clicked")
                self.assertEqual(asked, [asked_for])
                self.assertEqual(len(section.progress_dialog.success), 1)
                self.assertFalse(section.root.reboot_shown)
                section.refresh.assert_called_once()

    def test_what_no_repository_has_cannot_be_clicked(self):
        section = make_section(offered={"vulkan-radeon"})
        unavailable = action_buttons(section, "Unavailable")
        self.assertTrue(unavailable)
        self.assertFalse(any(button.get_sensitive() for button in unavailable))


class TestMesaVariants(unittest.TestCase):
    def listed(self, installed, offered) -> list[str]:
        variants = mesa_variants.with_active(installed)
        shown = mesa_data._visible_mesa_variants(variants, offered)
        return [variant["id"] for variant in shown]

    def test_lists_the_installed_one_and_those_on_offer(self):
        for installed, offered, expected in (
            ({"mesa"}, {"mesa", "mesa-amber", "mesa-big"}, {"stable", "amber", "big"}),
            ({"mesa"}, {"mesa", "mesa-tkg-stable"}, {"stable", "tkg-stable"}),
            ({"mesa-tkg-git"}, {"mesa"}, {"stable", "tkg-git"}),
        ):
            with self.subTest(offered=offered):
                self.assertEqual(set(self.listed(installed, offered)), expected)
        # With the repositories unread nothing is ruled out.
        self.assertEqual(
            len(self.listed({"mesa"}, None)), len(mesa_variants.variants())
        )

    def test_every_variant_is_described(self):
        rows = make_section(variants=mesa_variants.with_active({"mesa"}))._mesa_rows
        self.assertEqual(len(rows._children), len(mesa_variants.variants()))
        self.assertEqual(len(action_buttons(rows, "Active")), 1)


class TestMesaSwitch(unittest.TestCase):
    PLAN = MesaSwitchPlan("big", "mesa-big", install=["mesa-big", "lib32-mesa-big"])

    def switch(self, plan):
        """Press Switch on mesa-big's row, the plan being *plan*."""
        section = make_section(
            variants=[STABLE, {**STABLE, "id": "big", "active": False}]
        )
        [button] = action_buttons(section._mesa_rows, "Switch")
        with (
            patch("ui.base_page.threading.Thread") as thread,
            patch.object(mesa_variants, "plan_switch_here", side_effect=plan),
            shown_alerts() as alerts,
        ):
            button._emit("clicked")
            thread.call_args.kwargs["target"]()
        [alert] = alerts
        return section, alert

    def test_counts_once_the_variant_is_the_one_in_use(self):
        for installed, switched in (
            ({"mesa-big": "26.1-1"}, True),
            ({"mesa": "26.0-1"}, False),
        ):
            with (
                self.subTest(installed=installed),
                patch.object(pacman, "installed_versions", return_value=installed),
                pamac() as asked,
            ):
                section, alert = self.switch([self.PLAN])
                alert.answer("confirm")
                # Pamac finds what it replaces: a removal is never asked for.
                self.assertEqual(asked, [{"install": self.PLAN.install}])
                progress = section.progress_dialog
                self.assertEqual(bool(progress.success), switched)
                self.assertEqual(bool(progress.errors), not switched)
                self.assertEqual(section.root.reboot_shown, switched)
                section.refresh.assert_called_once()
        # It is named as the question named it.
        self.assertIn("BigLinux is not the Mesa in use", progress.output[-1])

    def test_a_failed_plan_says_why(self):
        _section, alert = self.switch(OSError("pacman not found"))
        self.assertEqual(list(alert.responses), ["ok"])
        self.assertIn("pacman not found", alert.get_body())


def nvidia_drivers(installed: str | None) -> list[VideoDriver]:
    return [
        VideoDriver(
            name=name,
            branch=branch,
            compatible=branch != "470xx",
            recommended=branch == "current",
            installed=name == installed,
        )
        for name, branch in (
            ("video-nvidia", "current"),
            ("video-nvidia-580xx", "580xx"),
            ("video-nvidia-470xx", "470xx"),
        )
    ]


class TestNvidiaDrivers(unittest.TestCase):
    def rows(self, installed: str | None, *, show_all=True):
        section = make_section(cards=[NVIDIA], video_drivers=nvidia_drivers(installed))
        section.set_show_all(show_all)
        return section, {
            driver.branch: row for row, driver in section._video_driver_rows
        }

    def test_each_branch_offers_what_it_can_do(self):
        for installed, labels in (
            (None, {"current": "Install", "580xx": "Install", "470xx": "Install"}),
            (
                "video-nvidia",
                {"current": "Remove", "580xx": "Switch", "470xx": "Install"},
            ),
        ):
            _section, rows = self.rows(installed)
            with self.subTest(installed=installed):
                buttons = {branch: row._children[-1] for branch, row in rows.items()}
                self.assertEqual(
                    {branch: b.get_label() for branch, b in buttons.items()}, labels
                )
                # The one that does not drive this card says so.
                self.assertFalse(buttons["470xx"].get_sensitive())
                self.assertEqual(
                    buttons["470xx"].get_tooltip_text(),
                    "Not compatible with your graphics card",
                )

    def test_only_the_recommended_branch_shows_at_first(self):
        section, rows = self.rows(None, show_all=False)
        shown = [branch for branch, row in rows.items() if row.get_visible()]
        self.assertEqual(shown, ["current"])
        self.assertFalse(section._nvidia_one_version_lbl.get_visible())

    def test_changes_name_the_drivers_and_go_to_the_core(self):
        for installed, branch, label, action in (
            (None, "580xx", "Install", "install_driver"),
            ("video-nvidia", "580xx", "Switch", "install_driver"),
            ("video-nvidia", "current", "Remove", "remove_driver"),
        ):
            with (
                self.subTest(label),
                pamac(),
                patch.object(gpu_drivers, action, return_value=True) as change,
            ):
                section, rows = self.rows(installed)
                [button] = action_buttons(rows[branch], label)
                alert = confirm(button._emit, "clicked")
                driver = change.call_args.kwargs["driver"]
                self.assertEqual(driver.branch, branch)
                self.assertIn(driver.display_name, alert.get_body())
                self.assertEqual(
                    "NVIDIA driver</b> to" in alert.get_body(), label == "Switch"
                )
                self.assertTrue(section.root.reboot_shown)
                section.refresh.assert_called_once()

    def test_a_module_built_here_warns_under_secure_boot(self):
        for secure_boot, kernel, warned in (
            (True, "linux-xanmod", True),
            (True, "linux-big", False),
            (False, "linux-xanmod", False),
        ):
            driver = VideoDriver(
                "video-nvidia", branch="current", module="nvidia", compatible=True
            )
            section = make_section(
                cards=[NVIDIA], video_drivers=[driver], offered={"linux-big-nvidia"}
            )
            for ask in (
                section._on_video_driver_install_clicked,
                section._on_video_driver_switch_clicked,
            ):
                with (
                    self.subTest(kernel=kernel, secure_boot=secure_boot),
                    patch.object(
                        mesa_page, "secure_boot_enabled", return_value=secure_boot
                    ),
                    patch.object(
                        kernel_packages, "installed_kernels", return_value=[kernel]
                    ),
                ):
                    with shown_alerts() as alerts:
                        ask(Gtk.Button(), driver)
                    self.assertEqual("Secure Boot" in alerts[0].get_body(), warned)
