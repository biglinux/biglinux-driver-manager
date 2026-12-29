"""The kernel page: how kernels are described and listed, and what installing
and removing one asks."""

import threading
import unittest
from unittest.mock import patch

from core.kernel_install_plan import KernelInstallPlan
from core.kernels import Kernels, RunningKernel
from gi.repository import Gtk
from screen import (
    WindowTest,
    buttons,
    make_kernel,
    press,
    settle,
    shown,
    texts,
    until,
)
from ui import kernel_page
from ui.kernel_types import kernel_kinds, version_order

RUNNING = make_kernel("linux612")
RETIRED = "No longer receives security updates"


class TestKinds(unittest.TestCase):
    def badges(self, **facts) -> list[str]:
        return [kind.badge for kind in kernel_kinds(make_kernel("linux", **facts))]

    def test_each_kind_has_its_badge(self):
        for facts, badges in (
            ({}, []),
            ({"lts": True}, ["LTS"]),
            ({"lts": True, "rt": True}, ["LTS", "RT"]),
            ({"xanmod": True}, ["XanMod"]),
            ({"cachyos": True}, ["CachyOS"]),
            ({"big": True}, ["BigLinux"]),
            ({"source": "local"}, ["Local"]),
            ({"source": "manual"}, ["Manual"]),
            ({"source": "unknown"}, []),
        ):
            with self.subTest(facts):
                self.assertEqual(self.badges(**facts), badges)

    def test_a_release_candidate_is_for_testing(self):
        # Manjaro packages the 7.4 release candidates as linux74 7.4.0rc2-3.
        for facts, testing in (
            ({"version": "7.4.0rc2-3"}, True),
            ({"version": "6.19-rc1"}, True),
            ({"version": "6.12.10-rt1"}, False),
            ({"version": "6.9.1-1"}, False),
            # The version installed decides, not the one offered.
            ({"version": "7.4.0rc2-1", "installed_version": "7.3.1-1"}, False),
            ({"version": "7.3.1-1", "installed_version": "7.4.0rc1-1"}, True),
        ):
            with self.subTest(facts):
                self.assertEqual("Testing" in self.badges(**facts), testing)

    def test_versions_sort_as_numbers(self):
        versions = ["6.6.50-1", "6.11.2-1", "6.1.100-1", "6.9.1-1"]
        kernels = [make_kernel("linux", version) for version in versions]
        self.assertEqual(
            [k["version"] for k in sorted(kernels, key=version_order)],
            ["6.1.100-1", "6.6.50-1", "6.9.1-1", "6.11.2-1"],
        )


class KernelTest(WindowTest):
    def open_with(self, *kernels, running="linux612", **facts) -> None:
        self.open("kernel", kernels=list(kernels), running_kernel=running, **facts)

    def cards(self) -> dict[str, Gtk.Widget]:
        """The cards of the page, by their titles."""
        return {
            texts(widget)[0]: widget
            for widget in shown(self.page())
            if widget.has_css_class("card")
        }


class TestLists(KernelTest):
    def test_the_running_card_shows_the_version_installed(self):
        self.open_with(
            make_kernel("linux-big", "7.4.0rc2-1", installed_version="7.3.1-1"),
            running="linux-big",
        )
        shown_card = " ".join(texts(self.cards()["Kernel in use"]))
        self.assertIn("linux-big  7.3.1-1", shown_card)
        self.assertNotIn("7.4.0rc2", shown_card)

    def test_a_retired_kernel_says_so_wherever_it_is(self):
        self.open_with(make_kernel("linux612", obsolete=True), make_kernel("linux66"))
        self.assertIn(RETIRED, texts(self.cards()["Kernel in use"]))
        self.assert_not_shown("Removal Recommended")
        self.open_with(RUNNING, make_kernel("linux66", obsolete=True))
        self.assertNotIn(RETIRED, texts(self.cards()["Kernel in use"]))
        self.assert_shown("Removal Recommended", f"linux66 6.12.1-1\n{RETIRED}")
        self.assertNotIn("Installed Kernels", self.cards())

    def test_each_kernel_is_offered_in_its_group(self):
        self.open_with(
            RUNNING,
            make_kernel("linux618", "6.18.1-1", installed=False, lts=True),
            make_kernel("linux612-x", "6.12.9-1", installed=False, lts=True),
            make_kernel("linux619", "6.19.1-1", installed=False),
            make_kernel("linux74", "7.4.0rc2-3", installed=False),
            make_kernel("linux618-rt", "6.18-rt1", installed=False, rt=True),
            make_kernel("linux-xanmod", "6.19-1", installed=False, xanmod=True),
            make_kernel("linux-big", "7.3.1-1", installed=False, big=True),
        )
        # Real-time kernels wait behind an expander.
        for widget in shown(self.page()):
            if isinstance(widget, Gtk.Expander):
                widget.set_expanded(True)
        settle()
        offered = {
            title: [b.get_tooltip_text().split()[-1] for b in buttons(card, "Install")]
            for title, card in self.cards().items()
        }
        self.assertEqual(
            list(offered.items()),
            [
                ("Kernel in use", []),
                ("BigLinux", ["linux-big"]),
                (
                    "LTS: Long Term Support (Recommended)",
                    ["linux618", "linux612-x"],
                ),
                ("Standard", ["linux619"]),
                ("XanMod (Performance)", ["linux-xanmod"]),
                ("Real-Time (Advanced)", ["linux618-rt"]),
                ("Testing (Release Candidates)", ["linux74"]),
            ],
        )

    def test_a_kernel_installed_by_hand_cannot_be_removed(self):
        self.open_with(RUNNING, make_kernel("6.20.0-custom", "6.20.0", source="manual"))
        self.assertEqual(buttons(self.page(), "Remove"), [])
        self.assert_shown("Not removable here")

    def test_the_last_backup_is_named(self):
        for others, named in (
            ([make_kernel("linux618")], True),
            ([make_kernel("linux618"), make_kernel("linux61", obsolete=True)], False),
        ):
            with self.subTest(others=len(others)):
                self.open_with(RUNNING, *others)
                self.assertEqual("Last backup" in texts(self.page()), named)

    def test_an_incomplete_list_says_why_and_reads_again(self):
        self.open_with(RUNNING, repository_errors=["error: extra.db"])
        self.assert_shown("The kernel list is incomplete", "error: extra.db")
        self.found.repository_errors.clear()
        press(self.button("Try Again"))
        self.detected(2)
        self.assert_not_shown("The kernel list is incomplete")


class TestInstall(KernelTest):
    def propose(self, plan: KernelInstallPlan | Exception):
        """The question or the message that follows Install."""
        self.open_with(RUNNING, make_kernel("linux619", installed=False))
        with patch.object(
            kernel_page, "plan_kernel_install", side_effect=[plan]
        ) as asked:
            dialog = self.ask("Install", "linux619")
        self.assertEqual(asked.call_args.args[1], "linux619")
        return dialog

    def test_confirms_every_package_and_asks_for_a_restart(self):
        plan = KernelInstallPlan("linux619", ["linux619", "linux619-headers"])
        self.assertIn("linux619\nlinux619-headers", texts(self.propose(plan)))
        self.answer("Install")
        self.assertTrue(self.result()[0])
        self.assertEqual(self.asked, [{"install": plan.packages}])
        self.assertTrue(self.restart_recommended())
        self.assertEqual(self.detections, 2)

    def test_a_failed_install_refreshes_too(self):
        self.refused = "no space left"
        self.propose(KernelInstallPlan("linux619", ["linux619"]))
        self.answer("Install")
        succeeded, said = self.result()
        self.assertFalse(succeeded)
        self.assertIn("no space left", said)
        self.assertFalse(self.restart_recommended())
        self.assertEqual(self.detections, 2)

    def test_a_warning_comes_before_the_question(self):
        for warning in ("no linux619-nvidia", ""):
            dialog = self.propose(
                KernelInstallPlan("linux619", ["linux619"], warning=warning)
            )
            first = dialog.get_body().split("\n\n")[0]
            with self.subTest(warning=warning):
                self.assertEqual("no linux619-nvidia" in first, bool(warning))

    def test_what_cannot_be_installed_says_why(self):
        for plan, reason in (
            (
                KernelInstallPlan("linux619", [], blocked_reason="no driver for it"),
                "no driver for it",
            ),
            (OSError("no database"), "no database"),
        ):
            with self.subTest(reason):
                dialog = self.propose(plan)
                self.assertIn("linux619", dialog.get_heading())
                self.assertIn(reason, dialog.get_body())
                self.answer("OK")
                self.assertEqual(self.asked, [])


class TestRemoval(KernelTest):
    """Removing a kernel takes its headers and the modules built for it."""

    OTHER = make_kernel("linux618", "6.18.1-1")
    OLD = (
        make_kernel("linux61", "6.1.1-1", obsolete=True),
        make_kernel("linux66", "6.6.1-1", obsolete=True),
    )

    def setUp(self):
        super().setUp()
        self.running: RunningKernel | None = None
        for name, answer in (
            ("installed_modules", lambda _self, name: [f"{name}-headers", "shared"]),
            ("running_kernel_in", lambda _self, _packages: self.running),
        ):
            stub = patch.object(Kernels, name, answer)
            stub.start()
            self.addCleanup(stub.stop)

    def test_names_its_packages_and_the_last_backup(self):
        remove_all = ("Remove all obsolete kernels", "", "Remove All")
        remove_other = ("Remove", "linux618", "Remove")
        for case, kernels, (label, about, confirm), removed, warned in (
            ("backup stays", (self.OTHER, *self.OLD), remove_all, self.OLD, False),
            ("no backup left", self.OLD, remove_all, self.OLD, True),
            (
                "retired one stays",
                (self.OTHER, *self.OLD),
                remove_other,
                [self.OTHER],
                False,
            ),
            ("last one", (self.OTHER,), remove_other, [self.OTHER], True),
        ):
            with (
                self.subTest(case),
                patch.object(Kernels, "remove", return_value=True) as remove,
            ):
                self.open_with(RUNNING, *kernels)
                question = self.ask(label, about)
                self.assertEqual("no fallback" in question.get_body(), warned)
                self.answer(confirm)
                self.assertTrue(self.result()[0])
                self.assertCountEqual(
                    remove.call_args.kwargs["packages"],
                    [k["name"] + end for k in removed for end in ("", "-headers")]
                    + ["shared"],
                )

    def test_the_running_kernel_is_kept(self):
        # After its update the running kernel's name is a guess, said as one.
        said = []
        for certain in (True, False):
            self.running = RunningKernel("linux618", certain)
            self.open_with(RUNNING, self.OTHER)
            message = self.ask("Remove", "linux618")
            said.append(message.get_body())
            self.assertEqual(said[-1], self.running.refusal)
            self.answer("OK")
        self.assertNotEqual(*said)


class TestPlanning(KernelTest):
    """A plan asks pacman, off the main loop, while its button waits."""

    def setUp(self):
        super().setUp()
        self.planned = threading.Event()
        self.addCleanup(self.planned.set)
        self.plans = 0
        stub = patch.object(kernel_page, "plan_kernel_install", self.plan)
        stub.start()
        self.addCleanup(stub.stop)
        self.open_with(RUNNING, make_kernel("linux619", installed=False))

    def plan(self, _kernels, name: str) -> KernelInstallPlan:
        self.plans += 1
        self.planned.wait()
        return KernelInstallPlan(name, [name])

    def test_the_button_waits_and_a_second_click_does_nothing(self):
        button = self.button("Install")
        press(button)
        self.assertFalse(button.is_sensitive())
        button.emit("clicked")
        settle()
        self.assertIsNone(self.dialog())
        self.planned.set()
        until(self.dialog)
        settle()
        self.assertEqual(self.plans, 1)
        self.assertTrue(button.is_sensitive())
        self.assertEqual(button.get_label(), "Install")

    def test_its_dialog_waits_for_the_one_open(self):
        press(self.button("Install"))
        # Another operation's progress is shown when the plan ends.
        progress = self.win.progress_dialog
        progress.show_progress("Removing linux61")
        self.planned.set()
        until(lambda: self.plans)
        settle()
        self.assertIs(self.dialog(), progress)
        progress.show_success("linux61 was removed.")
        self.answer("Close")
        until(self.dialog)
        self.assertEqual(self.dialog().get_heading(), "Install linux619")
