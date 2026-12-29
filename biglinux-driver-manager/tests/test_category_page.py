"""The page of one kind of device: what it lists, finds and changes."""

from unittest.mock import patch

from core import pacman
from core.devices import WiredLink
from core.driver_database import FirmwareEntry, PeripheralEntry
from gi.repository import Gtk
from package_fakes import package_lists
from screen import (
    WindowTest,
    buttons,
    make_database,
    make_item,
    press,
    settle,
    shown,
    texts,
)
from ui import category_page
from ui.base_page import SECURE_BOOT_NOTICE
from ui.category_page import AUR_NOTICE


def printers(brand: str, count: int, **facts) -> list[PeripheralEntry]:
    return [
        make_item(f"{brand}-model-{i}", PeripheralEntry, **facts) for i in range(count)
    ]


class CategoryTest(WindowTest):
    def open_with(self, *items, page="printer", show_all=False, **facts) -> None:
        self.open(page, database=make_database(*items), **facts)
        if show_all:
            self.show_all()

    def show_all(self) -> None:
        self.win.activate_action("win.show-all")
        settle()

    def listed(self) -> list[str]:
        """The packages of the rows shown, in their order."""
        return [
            widget.get_tooltip_text().split()[-1]
            for widget in shown(self.page())
            if isinstance(widget, Gtk.Button)
            and widget.get_label() in ("Install", "Remove")
        ]

    def search(self, query: str) -> None:
        [entry] = [w for w in shown(self.page()) if isinstance(w, Gtk.SearchEntry)]
        entry.set_text(query)
        entry.emit("search-changed")
        settle()


class TestList(CategoryTest):
    def test_counts_what_it_shows(self):
        self.open_with(
            make_item("rtl8821ce", detected=True),
            make_item("rtl8852au", installed=True),
            make_item("mt76"),
            page="wifi",
        )
        self.assert_shown("2 drivers · 1 detected · 1 installed")

    def test_what_this_computer_needs_comes_first(self):
        self.open_with(
            make_item("aic8800", installed=True),
            make_item("b43"),
            make_item("rtl8852au", detected=True),
            make_item(
                "rtl8821cu", detected=True, detected_device_name="Realtek RTL8821CU"
            ),
            page="wifi",
            show_all=True,
        )
        self.assertEqual(self.listed(), ["rtl8821cu", "rtl8852au", "b43", "aic8800"])
        self.assert_shown("Realtek RTL8821CU")

    def test_working_device_gets_no_suggestion(self):
        self.open_with(
            make_item("r8152", detected=True, device_driver="r8152"),
            make_item("rtl8821cu", detected=True),
            make_item("mt76"),
            page="wifi",
        )
        self.assertEqual(self.listed(), ["rtl8821cu"])
        self.show_all()
        self.assertCountEqual(self.listed(), ["r8152", "rtl8821cu", "mt76"])
        self.assert_shown("already works with built-in driver r8152")

    def test_row_tells_its_package_state(self):
        for facts, said in (
            ({"detected": True, "installed": True}, "Detected · Installed"),
            ({"detected": True}, "Detected · Not installed"),
            ({"installed": True}, "Installed"),
            ({"installed": True, "package": "r8101-dkms"}, "Package: r8101-dkms"),
            ({"installed": True, "in_repo": False}, "AUR"),
        ):
            with self.subTest(facts):
                self.open_with(make_item("r8101", **facts), page="wifi")
                self.assert_shown(said)

    def test_show_all_offered_for_hidden_drivers(self):
        offer = "Show drivers without detected compatibility"
        detected, other = make_item("rtl8821cu", detected=True), make_item("mt76")
        for items, offered in (((detected,), False), ((detected, other), True)):
            with self.subTest(items=len(items)):
                self.open_with(*items, page="wifi")
                self.assertEqual(bool(buttons(self.page(), offer)), offered)
        press(self.button(offer))
        self.assertCountEqual(self.listed(), ["rtl8821cu", "mt76"])
        self.assertEqual(buttons(self.page(), offer), [])

    def test_a_page_without_suggestions_says_so(self):
        for items, offered in (((), False), ((make_item("mt76"),), True)):
            with self.subTest(offered=offered):
                self.open_with(*items, page="wifi")
                self.assert_shown("No drivers needed for this category")
                self.assertEqual(len(buttons(self.page(), "Install")), 0)

    def test_wired_adapters_tell_whether_they_work(self):
        self.open(
            "ethernet",
            wired_links=[
                WiredLink("enp3s0", "r8169", True, 1000),
                WiredLink("enp4s0", "e1000e", None, None),
                WiredLink("enp5s0", "", False, None),
            ],
        )
        self.assert_shown(
            "Adapter enp3s0: working (driver r8169)\nCable connected · 1000 Mb/s",
            "Adapter enp4s0: working (driver e1000e)\nInterface disabled",
            "Adapter enp5s0: working (driver unknown)\nNo cable or link detected",
        )


class TestBrands(CategoryTest):
    """A long list is grouped by brand."""

    def brands(self) -> dict[str, Gtk.Expander]:
        return {
            texts(widget.get_label_widget())[0].split()[0]: widget
            for widget in shown(self.page())
            if isinstance(widget, Gtk.Expander)
        }

    def expanded(self) -> dict[str, bool]:
        return {name: group.get_expanded() for name, group in self.brands().items()}

    def test_brand_with_suggestion_leads_and_opens(self):
        brother, epson = printers("brother", 15), printers("epson", 10)
        epson[3].detected = True
        self.open_with(*brother, *epson, show_all=True)
        self.assertEqual(self.expanded(), {"Epson": True, "Brother": False})
        self.assertEqual(len(self.listed()), 10)
        self.assertEqual(self.listed()[0], "epson-model-3")

    def test_closed_brand_filled_when_opened(self):
        self.open_with(*printers("brother", 15), *printers("epson", 10), show_all=True)
        self.assertEqual(self.listed(), [])
        brother = self.brands()["Brother"]
        self.assertIsNone(brother.get_child())
        brother.set_expanded(True)
        settle()
        self.assertEqual(len(self.listed()), 15)

    def test_a_long_brand_arrives_whole(self):
        # More rows than one batch, one of them short.
        self.open_with(*printers("brother", 45), *printers("epson", 10), show_all=True)
        self.search("brother")
        self.assertEqual(len(self.listed()), 45)
        self.assertEqual(self.listed(), sorted(self.listed()))

    def test_brand_closed_while_it_fills(self):
        self.open_with(*printers("brother", 45), *printers("epson", 10), show_all=True)
        brother = self.brands()["Brother"]
        brother.set_expanded(True)
        brother.set_expanded(False)
        settle()
        brother.set_expanded(True)
        settle()
        self.assertEqual(len(self.listed()), 45)

    def test_new_list_keeps_brands_opened(self):
        """The printers found on the network arrive while someone looks."""
        self.open_with(*printers("brother", 15), *printers("epson", 10), show_all=True)
        self.brands()["Epson"].set_expanded(True)
        settle()
        self.win._categories["printer"].show_found(self.found.database.printers)
        settle()
        self.assertEqual(self.expanded(), {"Brother": False, "Epson": True})

    def test_rows_to_come_leave_the_place(self):
        """GTK draws between the batches, while the list is still short."""
        self.open_with(*printers("brother", 100), *printers("epson", 10), show_all=True)
        self.brands()["Brother"].set_expanded(True)
        settle()
        button = buttons(self.page(), "Install")[80]
        button.grab_focus()
        settle()
        view = button.get_ancestor(Gtk.ScrolledWindow).get_vadjustment()
        place = view.get_value()
        self.win._categories["printer"].show_found(self.found.database.printers)
        self.win.get_frame_clock().emit("layout")
        self.assertGreater(place, 0)
        self.assertEqual(view.get_value(), place)
        # GTK gives a removed control's focus to the first one of the page.
        self.assertIsNone(self.win.get_focus())

    def test_a_brand_hides_its_unrelated_drivers(self):
        brother = printers("brother", 15)
        brother[0].installed = True
        self.open_with(*brother, *printers("epson", 10))
        self.assertEqual(self.listed(), ["brother-model-0"])


class TestSearch(CategoryTest):
    def test_reaches_hidden_drivers(self):
        for grouped in (False, True):
            with self.subTest(grouped=grouped):
                self.open_with(
                    *printers("epson", 8), *(printers("brother", 15) if grouped else [])
                )
                self.assertEqual(self.listed(), [])
                self.search("epson-model-3")
                self.assertEqual(self.listed(), ["epson-model-3"])
                self.show_all()
                self.assertEqual(self.listed(), ["epson-model-3"])

    def test_brand_name_finds_its_drivers(self):
        self.open_with(*printers("brscan", 8), *printers("epson", 15))
        self.search("brother")
        self.assertEqual(len(self.listed()), 8)

    def test_no_match_says_so(self):
        self.open_with(*printers("epson", 8))
        self.search("no-such-driver")
        self.assert_shown("No matching drivers")
        self.assertEqual(
            buttons(self.page(), "Show drivers without detected compatibility"), []
        )

    def test_escape_clears_it(self):
        self.open_with(*printers("epson", 8))
        self.search("model-3")
        [entry] = [w for w in shown(self.page()) if isinstance(w, Gtk.SearchEntry)]
        entry.emit("stop-search")
        settle()
        self.assertEqual(entry.get_text(), "")

    def test_a_short_list_has_none(self):
        self.open_with(*printers("epson", 5), show_all=True)
        self.assertEqual(
            [w for w in shown(self.page()) if isinstance(w, Gtk.SearchEntry)], []
        )


class TestChanges(CategoryTest):
    def install(self, item) -> list[str]:
        """Install *item*, which is detected; the notes of its question."""
        self.open_with(item, page=item.category)
        question = self.ask("Install", item.package)
        said = question.get_body().split("\n\n")
        self.assertEqual(said[0], f"Install {item.package}?")
        self.answer("Install")
        return said[1:]

    def test_installs_the_package(self):
        offered = package_lists(offered=["rtl8821ce-dkms"])
        with patch.object(pacman, "shared_lists", return_value=offered):
            self.install(
                make_item("rtl8821ce", package="rtl8821ce-dkms", detected=True)
            )
            self.assertTrue(self.result()[0])
        self.assertEqual(self.asked, [{"install": ["rtl8821ce-dkms"]}])
        self.assertEqual(self.detections, 2)

    def test_the_question_says_what_to_weigh(self):
        built_in = "already works with the built-in driver r8152"
        for facts, secure_boot, notes in (
            ({"package": "brlaser"}, True, []),
            ({"package": "r8125-dkms"}, True, [SECURE_BOOT_NOTICE]),
            ({"package": "r8125-dkms"}, False, []),
            ({"package": "mt76-git", "in_repo": False}, True, [AUR_NOTICE]),
            ({"package": "r8152", "device_driver": "r8152"}, False, [built_in]),
        ):
            item = make_item("driver", detected=True, **facts)
            with (
                self.subTest(facts, secure_boot=secure_boot),
                patch.object(
                    category_page, "secure_boot_enabled", return_value=secure_boot
                ),
            ):
                self.open_with(item, page="wifi", show_all=True)
                question, *said = (
                    self.ask("Install", item.package).get_body().split("\n\n")
                )
                self.assertEqual(question, f"Install {item.package}?")
                self.assertEqual(len(said), len(notes))
                for text, expected in zip(said, notes):
                    self.assertIn(expected, text)

    def test_removes_the_package(self):
        self.open_with(
            make_item("rtl8821ce", package="rtl8821ce-dkms", installed=True),
            page="wifi",
        )
        self.ask("Remove", "rtl8821ce-dkms")
        self.answer("Remove")
        self.assertTrue(self.result()[0])
        self.assertEqual(self.asked, [{"remove": ["rtl8821ce-dkms"]}])

    def test_a_no_changes_nothing(self):
        self.open_with(make_item("r8101", installed=True), page="wifi")
        question = self.ask("Remove")
        # Enter and Escape mean no, too.
        self.assertEqual(question.get_default_response(), "cancel")
        self.assertEqual(question.get_close_response(), "cancel")
        self.answer("Cancel")
        self.assertIsNone(self.dialog())
        self.assertEqual(self.asked, [])

    def test_failure_refreshes_and_says_why(self):
        self.refused = "kept by another package"
        self.open_with(make_item("r8101", installed=True), page="wifi")
        self.ask("Remove")
        self.answer("Remove")
        succeeded, said = self.result()
        self.assertFalse(succeeded)
        self.assertIn("r8101 was not removed.", said)
        self.assertIn("kept by another package", said)
        self.assertEqual(self.detections, 2)
        self.assertFalse(self.restart_recommended())

    def test_boot_time_driver_asks_for_restart(self):
        for kind, page, restart in (
            (PeripheralEntry, "printer", False),
            (FirmwareEntry, "wifi", True),
        ):
            with self.subTest(page):
                self.open_with(
                    make_item("driver", kind, category=page, installed=True), page=page
                )
                self.ask("Remove")
                self.answer("Remove")
                _succeeded, said = self.result()
                self.assertEqual("once the computer restarts" in said, restart)
                self.assertEqual(self.restart_recommended(), restart)
