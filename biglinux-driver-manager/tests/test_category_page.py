"""The page of a driver category: what it lists, searches and changes."""

import unittest
from unittest.mock import MagicMock, patch

from core import pacman
from core.devices import WiredLink
from core.driver_database import FirmwareEntry, PeripheralEntry
from gi_fakes import shown_alerts
from package_fakes import package_lists
from page_fakes import (
    ProgressSpy,
    RebootRoot,
    action_buttons,
    confirm,
    make_item,
    pamac,
    shown_texts,
)
from ui import category_page
from utils import tooltip_helper


def make_section(items, category="printer"):
    section = category_page.CategorySection(
        title="Printers",
        description="Printer drivers",
        icon_name="printer-symbolic",
        category_id=category,
    )
    section.set_items(items)
    return section


def peripherals(name: str, count: int) -> list[PeripheralEntry]:
    return [make_item(f"{name}-model-{i}", PeripheralEntry) for i in range(count)]


def shown_names(section) -> set[str]:
    return {item.name for row, item in section._row_data if row.get_visible()}


def search(section, query: str) -> None:
    section._search_entry.set_text(query)
    section._search_entry._emit("search-changed")


class TestList(unittest.TestCase):
    def test_the_wait_shows_until_the_first_items(self):
        section = category_page.CategorySection("Wi-Fi", "", "wifi", "wifi")
        self.assertIsNotNone(section._loading_box)
        section.set_items([])
        self.assertIsNone(section._loading_box)
        self.assertTrue(section._empty_status.get_visible())

    def test_counts_what_it_shows(self):
        section = make_section([make_item("rtl8821ce", detected=True)])
        self.assertEqual(
            section._status_label.get_text(), "1 driver · 1 detected · 0 installed"
        )

    def test_a_device_the_kernel_drives_gets_no_suggestion(self):
        works = make_item("r8152", detected=True, device_driver="r8152")
        needed = make_item("rtl8821cu", detected=True)
        section = make_section([works, needed, make_item("mt76")])
        self.assertEqual(shown_names(section), {"rtl8821cu"})
        section.set_show_all(True)
        self.assertEqual(shown_names(section), {"r8152", "rtl8821cu", "mt76"})
        self.assertIn("built-in driver r8152", " ".join(shown_texts(section)))

    def test_show_all_is_offered_for_what_is_hidden(self):
        section = make_section([make_item("rtl8821cu", detected=True)])
        self.assertFalse(section._show_all_footer.get_visible())
        section.set_items([make_item("mt76"), make_item("rtl8821cu", detected=True)])
        self.assertTrue(section._show_all_footer.get_visible())
        section.set_show_all(True)
        self.assertFalse(section._show_all_footer.get_visible())

    def test_a_brand_hides_its_unrelated_drivers(self):
        brother = peripherals("brother", 15)
        brother[0].installed = True
        section = make_section(brother + peripherals("epson", 10))
        self.assertEqual(shown_names(section), {"brother-model-0"})
        section.set_show_all(True)
        self.assertEqual(len(shown_names(section)), 25)

    def test_the_driver_of_the_model_leads_its_brand(self):
        brother = peripherals("brother", 15)
        brother[3].detected = brother[8].detected = True
        brother[8].detected_device_name = "Brother DCP-1510"
        section = make_section(brother + peripherals("epson", 10))
        [rows] = [r for _, brand, r in section._brand_expanders if brand == "Brother"]
        self.assertEqual(
            [item.name for _row, item in rows[:2]],
            ["brother-model-8", "brother-model-3"],
        )

    def test_the_name_of_each_button_is_its_package(self):
        # GTK reads a labelled button by its label alone: the package reaches a
        # screen reader as its description, the tooltip.
        section = make_section(
            [
                make_item("rtl8821ce", installed=True),
                make_item("rtl8852au", detected=True),
            ]
        )
        for label, package in (("Remove", "rtl8821ce"), ("Install", "rtl8852au")):
            [button] = action_buttons(section, label)
            self.assertIn(package, button.get_tooltip_text())

    def test_the_popover_is_built_when_the_pointer_rests(self):
        with patch.object(tooltip_helper.Gtk, "Popover") as popover:
            section = make_section(peripherals("epson", 30))
            popover.assert_not_called()
            row = section._row_data[0][0]
            motion = row._controllers[-1]
            motion._widget = row
            motion._emit("enter", 1.0, 1.0)
        popover.assert_called_once()

    def test_wired_adapters_tell_whether_they_work(self):
        section = make_section([], "ethernet")
        section.set_link_status(
            [
                WiredLink("enp3s0", "r8169", True, 1000),
                WiredLink("enp4s0", "e1000e", None, None),
                WiredLink("enp5s0", "", False, None),
            ]
        )
        connected, disabled, unplugged = section._link_box._children
        self.assertIn("Cable connected · 1000 Mb/s", " ".join(row_labels(connected)))
        self.assertIn("Interface disabled", " ".join(row_labels(disabled)))
        self.assertIn("no extra driver is needed", " ".join(row_labels(unplugged)))
        section.set_link_status([])
        self.assertFalse(section._link_box.get_visible())


def row_labels(row) -> list[str]:
    return [label._label for label in row._children[1]._children]


class TestSearch(unittest.TestCase):
    def test_reaches_the_drivers_not_shown(self):
        for grouped in (False, True):
            section = make_section(
                peripherals("epson", 8)
                + (peripherals("brother", 15) if grouped else [])
            )
            with self.subTest(grouped=grouped):
                self.assertTrue(section._empty_status.get_visible())
                search(section, "epson-model-3")
                self.assertEqual(shown_names(section), {"epson-model-3"})
                self.assertTrue(section._list_box.get_visible())
                self.assertFalse(section._empty_status.get_visible())
                section.set_show_all(True)
                self.assertEqual(shown_names(section), {"epson-model-3"})

    def test_no_match_says_so(self):
        section = make_section(peripherals("epson", 8))
        search(section, "no-such-driver")
        self.assertEqual(section._empty_status.get_title(), "No matching drivers")
        self.assertFalse(section._list_box.get_visible())
        self.assertFalse(section._empty_show_all_btn.get_visible())

    def test_a_brand_name_finds_all_its_drivers(self):
        section = make_section(peripherals("epson", 8) + peripherals("brother", 15))
        search(section, "brother")
        self.assertEqual(len(shown_names(section)), 15)

    def test_a_hidden_search_filters_nothing(self):
        many = peripherals("epson", 8)
        section = make_section(many)
        section.set_show_all(True)
        search(section, "model-3")
        section.set_items(many[:3])
        self.assertFalse(section._search_entry.get_visible())
        self.assertEqual(len(shown_names(section)), 3)

    def test_escape_clears_it(self):
        section = make_section(peripherals("epson", 8))
        section._search_entry.set_text("model-3")
        section._search_entry._emit("stop-search")
        self.assertEqual(section._search_entry.get_text(), "")


class TestChanges(unittest.TestCase):
    def make_section(self, item):
        section = make_section([item])
        section.progress_dialog = ProgressSpy()
        section.refresh = MagicMock()
        section.set_refresh_handler(section.refresh)
        section.root = RebootRoot()
        section.get_root = lambda: section.root
        return section

    def test_installs_and_removes_the_package(self):
        for installed, label, asked_for in (
            (False, "Install", {"install": ["rtl8821ce-dkms"]}),
            (True, "Remove", {"remove": ["rtl8821ce-dkms"]}),
        ):
            item = make_item(
                "rtl8821ce",
                package="rtl8821ce-dkms",
                detected=True,
                installed=installed,
            )
            section = self.make_section(item)
            [button] = action_buttons(section, label)
            offered = package_lists(offered=["rtl8821ce-dkms"])
            with (
                self.subTest(label),
                patch.object(pacman, "shared_lists", return_value=offered),
                pamac() as asked,
            ):
                confirm(button._emit, "clicked")
                self.assertEqual(asked, [asked_for])
                self.assertEqual(len(section.progress_dialog.success), 1)
                section.refresh.assert_called_once()

    def test_a_failure_refreshes_and_gives_its_reason(self):
        section = self.make_section(make_item("r8101", installed=True))
        [button] = action_buttons(section, "Remove")
        with pamac(refused="kept by another package"):
            confirm(button._emit, "clicked")
        section.refresh.assert_called_once()
        [error] = section.progress_dialog.errors
        self.assertIn("kept by another package", error)
        self.assertFalse(section.root.reboot_shown)

    def test_only_what_boots_asks_for_a_restart(self):
        for kind, restart in ((PeripheralEntry, False), (FirmwareEntry, True)):
            section = self.make_section(make_item("driver", kind, installed=True))
            [button] = action_buttons(section, "Remove")
            with self.subTest(kind=kind), pamac():
                confirm(button._emit, "clicked")
                self.assertEqual(section.root.reboot_shown, restart)

    def test_a_request_for_an_installed_driver_is_answered(self):
        item = make_item("broadcom-wl", installed=True)
        section = self.make_section(item)
        self.assertIs(section.find_item("broadcom-wl"), item)
        self.assertIsNone(section.find_item("b43"))
        with shown_alerts() as alerts:
            section.prompt_install(item)
        [message] = alerts
        self.assertIn("broadcom-wl", message.get_body())
        self.assertEqual(list(message.responses), ["ok"])
