"""The kernel page: how kernels are described and listed, and what installing
and removing one asks."""

import unittest
from unittest.mock import MagicMock, patch

from core.kernel_install_plan import KernelInstallPlan
from core.kernels import RunningKernel
from gi.repository import Adw, Gtk
from gi_fakes import shown_alerts
from page_fakes import (
    ProgressSpy,
    RebootRoot,
    action_buttons,
    make_kernel,
    pamac,
    shown_texts,
)
from ui import kernel_page
from ui.kernel_card_builder import classify_kernel, version_sort_key


class TestClassification(unittest.TestCase):
    def badges(self, **facts) -> list[str]:
        ktype = classify_kernel(make_kernel("linux", **facts))
        self.assertTrue(ktype.type_desc)
        self.assertTrue(ktype.full_desc)
        return [text for text, _style in ktype.badge_entries]

    def test_each_kind_has_its_badge(self):
        for facts, badges in (
            ({}, []),
            ({"lts": True}, ["LTS"]),
            ({"lts": True, "rt": True}, ["LTS", "RT"]),
            ({"xanmod": True}, ["Xanmod"]),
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
            [k["version"] for k in sorted(kernels, key=version_sort_key)],
            ["6.1.100-1", "6.6.50-1", "6.9.1-1", "6.11.2-1"],
        )


def make_section(kernels, running="linux612", errors=()):
    section = kernel_page.KernelSection()
    section._secureboot_card.refresh = MagicMock()
    section.progress_dialog = ProgressSpy()
    section.root = RebootRoot()
    section.get_root = lambda: section.root
    section.refresh = MagicMock()
    section.set_refresh_handler(section.refresh)
    section.set_preloaded_data(kernels, running, list(errors))
    return section


RUNNING = make_kernel("linux612")


class TestLists(unittest.TestCase):
    def test_the_running_card_shows_the_version_installed(self):
        section = make_section(
            [make_kernel("linux-big", "7.4.0rc2-1", installed_version="7.3.1-1")],
            "linux-big",
        )
        shown = " ".join(shown_texts(section._running_box))
        self.assertIn("7.3.1-1", shown)
        self.assertNotIn("7.4.0rc2", shown)

    def test_a_retired_kernel_says_so_wherever_it_is(self):
        section = make_section(
            [make_kernel("linux612", obsolete=True), make_kernel("linux66")]
        )
        warning = "No longer receives security updates"
        self.assertIn(warning, shown_texts(section._running_box))
        self.assertFalse(section._obsolete_box.get_visible())
        section.set_preloaded_data(
            [RUNNING, make_kernel("linux66", obsolete=True)], "linux612", []
        )
        self.assertNotIn(warning, shown_texts(section._running_box))
        self.assertIn(warning, shown_texts(section._obsolete_box))
        self.assertFalse(section._installed_card.get_visible())

    def test_each_kernel_is_offered_in_its_group(self):
        section = make_section(
            [
                RUNNING,
                make_kernel("linux618", "6.18.1-1", installed=False, lts=True),
                make_kernel("linux619", "6.19.1-1", installed=False),
                make_kernel("linux74", "7.4.0rc2-3", installed=False),
                make_kernel("linux618-rt", "6.18-rt1", installed=False, rt=True),
                make_kernel("linux-xanmod", "6.19-1", installed=False, xanmod=True),
                make_kernel("linux-big", "7.3.1-1", installed=False, big=True),
            ]
        )
        offered = {}
        for card in section._available_container._children:
            heading = card._children[0]._children[0]._children[-1].get_text()
            offered[heading] = [
                button.get_tooltip_text().split()[-1]
                for button in action_buttons(card, "Install")
            ]
        self.assertEqual(
            offered,
            {
                "<b>BigLinux</b>": ["linux-big"],
                "<b>LTS — Long Term Support (Recommended)</b>": ["linux618"],
                "<b>Standard</b>": ["linux619"],
                "<b>Xanmod (Performance)</b>": ["linux-xanmod"],
                "<b>Real-Time (Advanced)</b>": ["linux618-rt"],
                "<b>Testing (Release Candidates)</b>": ["linux74"],
            },
        )

    def test_a_kernel_installed_by_hand_cannot_be_removed(self):
        section = make_section(
            [RUNNING, make_kernel("6.20.0-custom", "6.20.0", source="manual")]
        )
        self.assertEqual(action_buttons(section, "Remove"), [])
        self.assertIn("Not removable here", row_texts(section._installed_list))

    def test_the_last_backup_is_named(self):
        for others, named in (
            ([make_kernel("linux618")], True),
            ([make_kernel("linux618"), make_kernel("linux61", obsolete=True)], False),
        ):
            section = make_section([RUNNING, *others])
            with self.subTest(others=len(others)):
                self.assertEqual(
                    "Last backup" in row_texts(section._installed_list), named
                )

    def test_an_incomplete_list_says_why_and_reads_again(self):
        section = make_section([RUNNING], errors=["error: extra.db"])
        self.assertIn("error: extra.db", shown_texts(section._incomplete_box))
        [retry] = action_buttons(section._incomplete_box, "Try Again")
        retry._emit("clicked")
        section.refresh.assert_called_once()
        section.set_preloaded_data([RUNNING], "linux612", [])
        self.assertFalse(section._incomplete_box.get_visible())


def row_texts(box) -> list[str]:
    return [child._text for row in box._children for child in row._children]


class KernelChanges(unittest.TestCase):
    """The plans run at once, on the test's thread."""

    def setUp(self):
        thread = patch(
            "ui.base_page.threading.Thread",
            lambda target, daemon: MagicMock(start=target),
        )
        thread.start()
        self.addCleanup(thread.stop)


class TestInstall(KernelChanges):
    def install(self, plan):
        section = make_section([RUNNING, make_kernel("linux619", installed=False)])
        [button] = action_buttons(section, "Install")
        with (
            patch.object(
                kernel_page,
                "plan_kernel_install",
                side_effect=plan if isinstance(plan, Exception) else [plan],
            ) as asked,
            shown_alerts() as alerts,
        ):
            button._emit("clicked")
        asked.assert_called_once_with(section._kernels, "linux619")
        [alert] = alerts
        return section, alert

    def test_confirms_every_package_and_asks_for_a_restart(self):
        plan = KernelInstallPlan("linux619", ["linux619", "linux619-headers"])
        with pamac() as asked:
            section, alert = self.install(plan)
            self.assertIn("linux619-headers", alert._extra_child.get_label())
            alert.answer("confirm")
        self.assertEqual(asked, [{"install": plan.packages}])
        self.assertEqual(len(section.progress_dialog.success), 1)
        self.assertTrue(section.root.reboot_shown)
        section.refresh.assert_called_once()

    def test_a_failed_install_refreshes_too(self):
        plan = KernelInstallPlan("linux619", ["linux619"])
        with pamac(refused="no space left"):
            section, alert = self.install(plan)
            alert.answer("confirm")
        self.assertIn("no space left", section.progress_dialog.errors[0])
        self.assertFalse(section.root.reboot_shown)
        section.refresh.assert_called_once()

    def test_a_warning_comes_before_the_question(self):
        for warning in ("no linux619-nvidia", ""):
            plan = KernelInstallPlan("linux619", ["linux619"], warning=warning)
            _section, alert = self.install(plan)
            first = alert.get_body().split("\n\n")[0]
            self.assertEqual("no linux619-nvidia" in first, bool(warning))

    def test_what_cannot_be_installed_says_why(self):
        blocked = KernelInstallPlan("linux619", [], blocked_reason="no driver for it")
        for plan, reason in (
            (blocked, "no driver for it"),
            (OSError("no database"), "no database"),
        ):
            with self.subTest(reason):
                _section, alert = self.install(plan)
                self.assertEqual(list(alert.responses), ["ok"])
                self.assertIn("linux619", alert._heading)
                self.assertIn(reason, alert.get_body())


class TestRemoval(KernelChanges):
    def ask(self, kernels, press, running=None):
        section = make_section(kernels)
        section._kernels = MagicMock()
        section._kernels.installed_modules.side_effect = lambda name: [
            f"{name}-headers",
            "shared-module",
        ]
        section._kernels.running_kernel_in.return_value = running
        with shown_alerts() as alerts:
            press(section)
        [alert] = alerts
        return section, alert

    def test_names_its_packages_and_the_last_backup(self):
        other = make_kernel("linux618", "6.18.1-1")
        old = [make_kernel(name, obsolete=True) for name in ("linux61", "linux66")]

        def remove_all(section):
            section._bulk_remove_btn._emit("clicked")

        def remove_other(section):
            action_buttons(section._installed_list, "Remove")[0]._emit("clicked")

        for case, kernels, press, removed, warned in (
            ("backup stays", [other, *old], remove_all, old, False),
            ("no backup left", old, remove_all, old, True),
            ("retired one stays", [other, *old], remove_other, [other], False),
            ("last one", [other], remove_other, [other], True),
        ):
            with self.subTest(case):
                section, alert = self.ask([RUNNING, *kernels], press)
                self.assertEqual("no fallback" in alert.get_body(), warned)
                with pamac():
                    alert.answer("confirm")
                packages = section._kernels.remove.call_args.kwargs["packages"]
                self.assertCountEqual(
                    packages,
                    [k["name"] + end for k in removed for end in ("", "-headers")]
                    + ["shared-module"],
                )
                self.assertTrue(section.root.reboot_shown)
                section.refresh.assert_called_once()

    def test_the_running_kernel_is_kept(self):
        # After its update the running kernel's name is a guess, said as one.
        def remove_other(section):
            action_buttons(section._installed_list, "Remove")[0]._emit("clicked")

        said = []
        for certain in (True, False):
            running = RunningKernel("linux618", certain)
            _section, alert = self.ask(
                [RUNNING, make_kernel("linux618")], remove_other, running
            )
            self.assertEqual(list(alert.responses), ["ok"])
            said.append((alert._heading, alert.get_body()))
        self.assertNotEqual(said[0][0], said[1][0])
        self.assertEqual(said[1][1], RunningKernel("linux618", False).refusal)


class TestPlanning(unittest.TestCase):
    """A plan asks pacman, off the main loop, while its button waits."""

    def setUp(self):
        self.section = make_section([RUNNING, make_kernel("linux619", installed=False)])
        self.button = Gtk.Button(label="Install")
        thread = patch("ui.base_page.threading.Thread")
        self.thread = thread.start()
        self.addCleanup(thread.stop)

    def finish(self):
        self.thread.call_args.kwargs["target"]()

    def test_the_button_waits_and_a_second_click_does_nothing(self):
        plan, on_plan = MagicMock(return_value="plan"), MagicMock()
        for _click in range(2):
            self.section._plan_in_background(self.button, plan, on_plan, MagicMock())
        plan.assert_not_called()
        self.thread.assert_called_once()
        self.assertFalse(self.button._sensitive)
        self.assertTrue(self.section.planning())
        self.finish()
        on_plan.assert_called_once_with("plan")
        self.assertTrue(self.button._sensitive)
        self.assertEqual(self.button.get_label(), "Install")
        self.assertFalse(self.section.planning())

    def test_no_thread_to_start_ends_it(self):
        self.thread.return_value.start.side_effect = RuntimeError("no thread")
        on_error = MagicMock()
        self.section._plan_in_background(self.button, list, MagicMock(), on_error)
        on_error.assert_called_once()
        self.assertTrue(self.button._sensitive)
        self.assertFalse(self.section.planning())

    def test_its_dialog_waits_for_the_one_open(self):
        # Another operation's progress dialog is open when the plan ends.
        window = Adw.ApplicationWindow()
        self.section.get_root = lambda: window
        progress = Adw.Dialog()
        progress.present(window)
        on_plan = MagicMock()
        self.section._plan_in_background(self.button, list, on_plan, MagicMock())
        self.finish()
        on_plan.assert_not_called()
        self.assertTrue(self.section.planning())
        progress.close()
        on_plan.assert_called_once()
        self.assertFalse(self.section.planning())
