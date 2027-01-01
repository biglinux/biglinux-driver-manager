"""The video page: the graphics cards, the Mesa variants, the NVIDIA drivers and
the packages of each purpose."""

from unittest.mock import patch

from core import gpu_drivers, kernel_packages, mesa_variants, pacman
from core.gpu_drivers import VideoDriver
from core.graphics_cards import GraphicsCard
from core.mesa_variants import MesaSwitchPlan
from gi.repository import Gtk
from screen import AMD, NVIDIA, WindowTest, buttons, settle, shown, texts, until
from ui import video_page

UNDRIVEN = GraphicsCard("nvidia", "GA106 [RTX A2000]", None)


class VideoTest(WindowTest):
    def open_with(self, *, show_all=False, **facts) -> None:
        self.open("video", **facts)
        if show_all:
            self.win.activate_action("win.show-all")
            settle()

    def card(self, title: str) -> Gtk.Widget:
        [found] = [
            widget
            for widget in shown(self.page())
            if widget.has_css_class("card") and texts(widget)[0] == title
        ]
        return found


class TestCards(VideoTest):
    def test_cards_name_their_drivers(self):
        self.open_with(cards=[AMD, NVIDIA, UNDRIVEN])
        self.assert_shown(
            "AMD Radeon 780M: Mesa driver\n"
            "NVIDIA GeForce GTX 1660 Ti: NVIDIA proprietary driver (not Mesa)\n"
            "NVIDIA RTX A2000: No driver in use"
        )

    def test_nvidia_offered_to_supported_cards(self):
        for compatible in (True, False):
            driver = VideoDriver(
                "video-nvidia", branch="current", compatible=compatible
            )
            with self.subTest(compatible=compatible):
                self.open_with(cards=[UNDRIVEN], video_drivers=[driver])
                shown_texts = "\n".join(texts(self.page()))
                self.assertEqual(
                    "You can install the official proprietary driver" in shown_texts,
                    compatible,
                )
                self.assertEqual(
                    "No NVIDIA driver supports this graphics card." in shown_texts,
                    not compatible,
                )

    def test_proprietary_driver_explains_mesa(self):
        # The package can be installed while no card uses the driver.
        installed = {"nvidia-580xx-utils": "580.126.18-1"}
        for cards, noted in (
            ([NVIDIA], True),
            ([AMD, NVIDIA], True),
            ([UNDRIVEN], False),
            ([AMD], False),
        ):
            with self.subTest(cards=[card.name for card in cards]):
                self.open_with(cards=cards, installed=installed)
                self.assertEqual(
                    "You are using the NVIDIA proprietary driver"
                    in "\n".join(texts(self.page())),
                    noted,
                )


class TestPurposes(VideoTest):
    GAMING = "Gaming & 3D Graphics"

    def state(self, title: str) -> str | None:
        """What the icon at the end of a card's header says."""
        said = [
            widget.get_tooltip_text()
            for widget in shown(self.card(title))
            if isinstance(widget, Gtk.Image) and widget.get_tooltip_text()
        ]
        return said[0] if said else None

    def test_extra_packages_count_as_optional(self):
        # With the proprietary driver this computer does not use vulkan-nouveau.
        installed = {"nvidia-utils": "1", "lib32-mesa": "1"}
        for show_all in (False, True):
            self.open_with(cards=[NVIDIA], installed=installed, show_all=show_all)
            with self.subTest(show_all=show_all):
                self.assertEqual(
                    "vulkan-nouveau" in texts(self.card(self.GAMING)), show_all
                )
                self.assertEqual(
                    self.state(self.GAMING), "All recommended packages installed"
                )

    def test_missing_package_shown_in_card(self):
        self.open_with(installed={"mesa": "1"})
        self.assertEqual(self.state(self.GAMING), "Some packages not installed")

    def test_packages_are_installed_and_removed(self):
        for installed, label, asked_for in (
            ({}, "Install", {"install": ["vulkan-radeon"]}),
            ({"vulkan-radeon": "1"}, "Remove", {"remove": ["vulkan-radeon"]}),
        ):
            self.asked.clear()
            with self.subTest(label):
                self.open_with(
                    installed={"mesa": "1", **installed}, offered={"vulkan-radeon"}
                )
                self.ask(label, f"{label} vulkan-radeon")
                self.answer(label)
                self.assertTrue(self.result()[0])
                self.assertEqual(self.asked, [asked_for])
                self.assertFalse(self.restart_recommended())

    def test_unavailable_variant_cannot_be_clicked(self):
        self.open_with(offered={"vulkan-radeon"})
        unavailable = buttons(self.page(), "Unavailable")
        self.assertTrue(unavailable)
        self.assertFalse(any(button.is_sensitive() for button in unavailable))


class TestMesaSwitch(VideoTest):
    PLAN = MesaSwitchPlan("big", "mesa-big", install=["mesa-big", "lib32-mesa-big"])

    def test_success_needs_the_variant_in_use(self):
        for installed, switched in (
            ({"mesa-big": "26.1-1"}, True),
            ({"mesa": "26.0-1"}, False),
        ):
            self.asked.clear()
            with (
                self.subTest(installed),
                patch.object(mesa_variants, "plan_switch_here", return_value=self.PLAN),
                patch.object(pacman, "installed_versions", return_value=installed),
            ):
                self.open_with()
                question = self.ask("Switch", "Switch to mesa-big")
                self.assertIn("mesa-big\nlib32-mesa-big", texts(question))
                self.answer("Switch")
                succeeded, said = self.result()
                # Pamac finds what it replaces: a removal is never asked for.
                self.assertEqual(self.asked, [{"install": self.PLAN.install}])
                self.assertEqual(succeeded, switched)
                self.assertEqual(self.restart_recommended(), switched)
        self.assertIn("mesa-big is not the Mesa in use", said)

    def test_a_failed_plan_says_why(self):
        with patch.object(
            mesa_variants, "plan_switch_here", side_effect=OSError("pacman not found")
        ):
            self.open_with()
            message = self.ask("Switch", "Switch to mesa-big")
        self.assertIn("pacman not found", message.get_body())
        self.answer("OK")
        self.assertEqual(self.asked, [])


def nvidia_drivers(
    installed: str | None = None, compatible: tuple[str, ...] = ("current", "580xx")
) -> list[VideoDriver]:
    return [
        VideoDriver(
            name=name,
            branch=branch,
            compatible=branch in compatible,
            recommended=branch == compatible[0],
            installed=name == installed,
            packages=(f"nvidia-{branch}-utils".replace("-current", ""),),
        )
        for name, branch in (
            ("video-nvidia", "current"),
            ("video-nvidia-580xx", "580xx"),
        )
    ]


class TestNvidiaDrivers(VideoTest):
    TITLE = "NVIDIA Proprietary Driver"
    ONE_VERSION = "Only one version can be active at a time."

    def offers(self) -> list[tuple[str, str, bool]]:
        return [
            (widget.get_label(), widget.get_tooltip_text(), widget.is_sensitive())
            for widget in shown(self.card(self.TITLE))
            if isinstance(widget, Gtk.Button)
        ]

    def test_branches_offer_their_actions(self):
        both = ("current", "580xx")
        for installed, compatible, offers in (
            (
                None,
                both,
                [
                    ("Install", "Install NVIDIA driver", True),
                    ("Install", "Install NVIDIA 580xx driver", True),
                ],
            ),
            (
                None,
                ("580xx",),
                [
                    ("Install", "Install NVIDIA 580xx driver", True),
                    ("Install", "Not compatible with your graphics card", False),
                ],
            ),
            (
                "video-nvidia",
                both,
                [
                    ("Remove", "Remove NVIDIA driver", True),
                    (
                        "Switch",
                        "Switch from NVIDIA driver to NVIDIA 580xx driver",
                        True,
                    ),
                ],
            ),
        ):
            with self.subTest(installed=installed, compatible=compatible):
                self.open_with(
                    cards=[NVIDIA],
                    video_drivers=nvidia_drivers(installed, compatible),
                    show_all=True,
                )
                self.assertEqual(self.offers(), offers)
                self.assert_shown(self.ONE_VERSION)

    def test_branch_without_repository_is_unavailable(self):
        self.open_with(
            cards=[NVIDIA],
            video_drivers=nvidia_drivers(),
            offered=dict.fromkeys(["nvidia-utils"]),
            show_all=True,
        )
        self.assertEqual(
            [label for label, _tooltip, _sensitive in self.offers()],
            ["Install", "Unavailable"],
        )
        self.assertEqual(
            [sensitive for _label, _tooltip, sensitive in self.offers()],
            [True, False],
        )

    def test_recommended_branch_shown_first(self):
        self.open_with(cards=[NVIDIA], video_drivers=nvidia_drivers())
        self.assertEqual(self.offers(), [("Install", "Install NVIDIA driver", True)])
        self.assert_not_shown(self.ONE_VERSION)

    def test_changes_name_drivers_for_core(self):
        for installed, branch, label, action, question in (
            (
                None,
                "580xx",
                "Install",
                "install_driver",
                "Install NVIDIA 580xx driver?",
            ),
            (
                "video-nvidia",
                "580xx",
                "Switch",
                "install_driver",
                "Switch from NVIDIA driver to NVIDIA 580xx driver?",
            ),
            (
                "video-nvidia",
                "current",
                "Remove",
                "remove_driver",
                "Remove NVIDIA driver?",
            ),
        ):
            with (
                self.subTest(label),
                patch.object(gpu_drivers, action, return_value=True) as change,
            ):
                self.open_with(
                    cards=[NVIDIA],
                    video_drivers=nvidia_drivers(installed),
                    show_all=True,
                )
                [button] = [
                    b
                    for b in buttons(self.card(self.TITLE), label)
                    if b.is_sensitive()
                    and ("580xx" in b.get_tooltip_text()) == (branch == "580xx")
                ]
                button.emit("clicked")
                until(self.dialog)
                self.assertIn(question, self.dialog().get_body())
                settle()
                self.answer(label)
                self.assertTrue(self.result()[0])
                self.assertEqual(change.call_args.kwargs["driver"].branch, branch)
                self.assertTrue(self.restart_recommended())

    def test_local_module_warns_under_secure_boot(self):
        for secure_boot, kernel, warned in (
            (True, "linux-xanmod", True),
            (True, "linux-big", False),
            (False, "linux-xanmod", False),
        ):
            for installed in (None, "video-nvidia-580xx"):
                drivers = nvidia_drivers(installed)
                drivers[0].module = "nvidia"
                with (
                    self.subTest(kernel=kernel, secure_boot=secure_boot),
                    patch.object(
                        video_page, "secure_boot_enabled", return_value=secure_boot
                    ),
                    patch.object(
                        kernel_packages, "installed_kernels", return_value=[kernel]
                    ),
                ):
                    self.open_with(
                        cards=[NVIDIA],
                        video_drivers=drivers,
                        offered={"linux-big-nvidia", *drivers[0].packages},
                    )
                    label = "Switch" if installed else "Install"
                    [button] = buttons(self.card(self.TITLE), label)
                    button.emit("clicked")
                    until(self.dialog)
                    self.assertEqual("Secure Boot" in self.dialog().get_body(), warned)
