"""The page of everything installed, grouped by category."""

import unittest
from unittest.mock import MagicMock

from core.driver_database import FirmwareEntry, PeripheralEntry
from core.gpu_drivers import VideoDriver
from page_fakes import (
    ProgressSpy,
    RebootRoot,
    action_buttons,
    confirm,
    make_item,
    make_kernel,
    pamac,
)
from ui import installed_page

MESA = {"id": "stable", "name": "mesa", "detect_package": "mesa", "active": True}


def make_page(entries=(), **facts):
    page = installed_page.InstalledPage()
    page.progress_dialog = ProgressSpy()
    defaults = {
        "kernels": [],
        "running_kernel": "",
        "video_drivers": [],
        "mesa_variants": [],
    }
    page.set_installed_data(entries=list(entries), **defaults | facts)
    return page


def groups(page) -> dict[str, list[tuple[str, str]]]:
    return {
        group.get_title(): [
            (row._kwargs["title"], row._kwargs["subtitle"]) for row in group._children
        ]
        for group in page._list_box._children
    }


class TestInstalledPage(unittest.TestCase):
    def test_lists_each_kind_under_its_category(self):
        page = make_page(
            [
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
            ],
            kernels=[make_kernel("linux612"), make_kernel("linux618", "6.18.1-1")],
            running_kernel="linux612",
            video_drivers=[
                VideoDriver("video-nvidia", info="Proprietary", branch="current"),
                VideoDriver("video-nvidia-580xx", branch="580xx", installed=True),
            ],
            mesa_variants=[MESA, {**MESA, "id": "big", "active": False}],
        )
        self.assertEqual(
            groups(page),
            {
                "Kernels": [
                    ("linux612", "Running · 6.12.1-1"),
                    ("linux618", "6.18.1-1"),
                ],
                "Video / GPU": [("NVIDIA 580xx driver", ""), ("mesa", "Stable")],
                "Wi-Fi": [("rtl8xxxu", "Detected · RTL8192")],
                "Bluetooth": [("bt-firmware", "Bluetooth firmware")],
            },
        )
        self.assertEqual(
            page._summary_label.get_text(), "6 installed drivers · 4 categories"
        )

    def test_nothing_installed_says_so(self):
        page = make_page([make_item("rtl8xxxu")])
        self.assertTrue(page._empty_status.get_visible())
        self.assertFalse(page._summary_label.get_visible())

    def test_removes_only_what_no_other_page_does(self):
        module = make_item("rtl8xxxu", package="rtl8xxxu-dkms", installed=True)
        page = make_page(
            [module],
            kernels=[make_kernel("linux612")],
            running_kernel="linux612",
            mesa_variants=[MESA],
        )
        page.get_root = MagicMock(return_value=RebootRoot())
        refresh = MagicMock()
        page.set_refresh_handler(refresh)
        [button] = action_buttons(page, "Remove")
        self.assertIn("rtl8xxxu-dkms", button.get_tooltip_text())
        with pamac() as asked:
            confirm(button._emit, "clicked")
        self.assertEqual(asked, [{"remove": ["rtl8xxxu-dkms"]}])
        refresh.assert_called_once()
        self.assertTrue(page.get_root().reboot_shown)
        self.assertEqual(len(page.progress_dialog.success), 1)
