"""The page of everything installed, by category."""

from core import mesa_variants
from core.driver_database import FirmwareEntry, PeripheralEntry
from core.gpu_drivers import VideoDriver
from gi.repository import Adw
from screen import WindowTest, make_database, make_item, make_kernel, shown


class TestInstalledPage(WindowTest):
    def groups(self) -> dict[str, list[tuple[str, str]]]:
        return {
            group.get_title(): [
                (row.get_title(), row.get_subtitle())
                for row in shown(group)
                if isinstance(row, Adw.ActionRow)
            ]
            for group in shown(self.page())
            if isinstance(group, Adw.PreferencesGroup)
        }

    def test_lists_each_kind_under_its_category(self):
        self.open(
            "installed",
            database=make_database(
                make_item(
                    "rtl8xxxu",
                    detected=True,
                    installed=True,
                    detected_device_name="RTL8192",
                ),
                make_item(
                    "bt-firmware",
                    FirmwareEntry,
                    category="bluetooth",
                    description="Bluetooth firmware",
                    installed=True,
                ),
                make_item("brlaser", PeripheralEntry),
            ),
            kernels=[
                make_kernel("linux612"),
                make_kernel("linux618", "6.18.1-1"),
                make_kernel("linux619", installed=False),
            ],
            video_drivers=[
                VideoDriver("video-nvidia", branch="current"),
                VideoDriver("video-nvidia-580xx", branch="580xx", installed=True),
            ],
            mesa_variant=mesa_variants.find("big"),
        )
        self.assertEqual(
            self.groups(),
            {
                "Kernels": [
                    ("linux612", "Running · 6.12.1-1"),
                    ("linux618", "6.18.1-1"),
                ],
                "Video / GPU": [
                    ("NVIDIA 580xx driver", "Proprietary"),
                    ("mesa-big", "BigLinux"),
                ],
                "Wi-Fi": [("rtl8xxxu", "Detected · RTL8192")],
                "Bluetooth": [("bt-firmware", "Bluetooth firmware")],
            },
        )
        self.assert_shown("6 installed drivers · 4 categories")

    def test_removes_only_what_no_other_page_does(self):
        self.open(
            "installed",
            database=make_database(
                make_item("rtl8xxxu", package="rtl8xxxu-dkms", installed=True)
            ),
        )
        self.ask("Remove", "rtl8xxxu-dkms")
        self.answer("Remove")
        self.assertTrue(self.result()[0])
        self.assertEqual(self.asked, [{"remove": ["rtl8xxxu-dkms"]}])
        self.assertTrue(self.restart_recommended())
        self.assertEqual(self.detections, 2)
