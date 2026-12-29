"""core.gpu_mode: the files of each mode on a hybrid machine."""

import subprocess
import unittest
import unittest.mock
from pathlib import Path
from tempfile import TemporaryDirectory

from core import gpu_fallback, gpu_mode, system_files
from core.pci import PciDevice
from gpu_fakes import ADA, HYBRID, with_display_managers


class TestModes(unittest.TestCase):
    def test_nvidia_mode_hooks_installed_display_managers(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            with_display_managers(root, "lightdm")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertIn(gpu_mode.NVIDIA_PRIMARY_XORG, change.written)
            self.assertIn(gpu_mode.LIGHTDM_DROPIN, change.written)
            self.assertNotIn(gpu_mode.SDDM_DROPIN, change.written)  # no SDDM here
            self.assertIn(gpu_mode.SESSION_AUTOSTART, change.written)
            self.assertIn("0x00", (root / gpu_mode.MODE_MODPROBE).read_text())
            self.assertTrue(change.needs_initramfs)
            self.assertEqual(gpu_mode.read_mode(root), "nvidia")

    def test_display_manager_link_followed_in_target(self):
        """Guards: regression: an absolute link on the way to the marker was
        followed into the running system."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "target-usr/bin").mkdir(parents=True)
            (root / "target-usr/bin/sddm").write_text("")
            (root / "usr").symlink_to("/target-usr")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertIn(gpu_mode.SDDM_DROPIN, change.written)

    def test_links_resolve_inside_the_target(self):
        """Guards: regression: a marker, the mode file or LightDM's folder as
        an absolute link were read through the running system."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "usr/bin").mkdir(parents=True)
            # Exists in the running system, not in the target: no SDDM there.
            (root / "usr/bin/sddm").symlink_to("/proc")
            (root / "srv/lightdm").mkdir(parents=True)
            (root / "srv/lightdm/lightdm.conf").write_text(
                "[Seat:*]\ndisplay-setup-script=/usr/bin/x\n"
            )
            (root / "etc").mkdir()
            (root / "etc/lightdm").symlink_to("/srv/lightdm")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertNotIn(gpu_mode.SDDM_DROPIN, change.written)
            self.assertIn(gpu_mode.LIGHTDM_DROPIN, change.written)
            self.assertTrue(any("lightdm.conf sets" in n for n in change.notes))

            (root / "srv/mode").write_text("hybrid\n")
            (root / gpu_mode.MODE_FILE).unlink()
            (root / gpu_mode.MODE_FILE).symlink_to("/srv/mode")
            self.assertEqual(gpu_mode.read_mode(root), "hybrid")

    def test_marker_in_link_loop_is_absent(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/sddm").symlink_to("/usr/bin/sddm")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertNotIn(gpu_mode.SDDM_DROPIN, change.written)
            self.assertEqual(gpu_mode.read_mode(root), "nvidia")

    def test_linked_mode_file_is_removed(self):
        """Guards: regression: a managed link whose target exists only inside
        the root was left, keeping the NVIDIA blacklist of integrated mode."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "target-only.conf").write_text("blacklist nvidia\n")
            (root / gpu_mode.MODE_MODPROBE).parent.mkdir(parents=True)
            (root / gpu_mode.MODE_MODPROBE).symlink_to("/target-only.conf")
            change = gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertIn(gpu_mode.MODE_MODPROBE, change.removed)
            self.assertFalse((root / gpu_mode.MODE_MODPROBE).is_symlink())
            self.assertTrue(change.needs_initramfs)

    def test_mode_read_where_it_was_written(self):
        """Guards: regression: under a linked folder of another root the mode
        was read from the running system."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "target-etc").mkdir()
            (root / "etc").symlink_to("/target-etc")
            gpu_mode.apply_mode("integrated", HYBRID, root)
            self.assertEqual(gpu_mode.read_mode(root), "integrated")

    def test_lightdm_override_of_mode_is_reported(self):
        # LightDM reads lightdm.conf after lightdm.conf.d: its script wins.
        for conf, reported in (
            ("# configuração\n[Seat:*]\ndisplay-setup-script=/usr/bin/x\n", True),
            ("[Seat:*]\n#display-setup-script=/usr/bin/x\n", False),
            ("[LightDM]\ndisplay-setup-script=/usr/bin/x\n", False),
        ):
            with TemporaryDirectory() as t:
                root = Path(t)
                with_display_managers(root, "lightdm")
                (root / "etc/lightdm/lightdm.conf").write_text(conf, "latin-1")
                change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertEqual(
                any("lightdm.conf sets" in n for n in change.notes), reported, conf
            )

    def test_missing_file_leaves_mode_incomplete(self):
        for mode, complete in (("nvidia", False), ("integrated", True)):
            with TemporaryDirectory() as t, self.subTest(mode):
                root = Path(t)
                with_display_managers(root, "lightdm")
                gpu_mode.apply_mode(mode, HYBRID, root)
                self.assertTrue(gpu_mode.is_complete(mode, root))
                with_display_managers(root, "sddm")
                self.assertEqual(gpu_mode.is_complete(mode, root), complete)
        with TemporaryDirectory() as t:
            self.assertTrue(gpu_mode.is_complete("hybrid", Path(t)))
            self.assertFalse(gpu_mode.is_complete("integrated", Path(t)))

    def test_back_to_hybrid_removes_every_override(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            with_display_managers(root, "lightdm", "sddm", "gdm")
            gpu_mode.apply_mode("nvidia", HYBRID, root)
            change = gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertEqual(change.written, [])
            for relative in (
                gpu_mode.MODE_MODPROBE,
                gpu_mode.NVIDIA_PRIMARY_XORG,
                gpu_mode.LIGHTDM_DROPIN,
                gpu_mode.SDDM_DROPIN,
                gpu_mode.SESSION_AUTOSTART,
                gpu_mode.GDM_GREETER_AUTOSTART,
            ):
                self.assertFalse((root / relative).exists(), relative)
            self.assertEqual(gpu_mode.read_mode(root), "hybrid")
            self.assertIn("switcheroo-control.service", change.services)

    def test_unreadable_mode_file_counts_as_none(self):
        for content in (b"\xff\xfe", "²".encode(), b"turbo"):
            with TemporaryDirectory() as t, self.subTest(content):
                mode = Path(t) / gpu_mode.MODE_FILE
                mode.parent.mkdir(parents=True)
                mode.write_bytes(content)
                self.assertIsNone(gpu_mode.read_mode(Path(t)))

    def test_integrated_lets_the_card_sleep(self):
        """Guards: idle power: a card no driver holds stays fully on until the
        rule lets it sleep, and only this mode leaves it without one."""
        with TemporaryDirectory() as t:
            root = Path(t)
            gpu_mode.apply_mode("integrated", HYBRID, root)
            rules = root / gpu_mode.INTEGRATED_POWER_UDEV
            self.assertIn('ATTR{power/control}="auto"', rules.read_text())
            verified = subprocess.run(
                ["udevadm", "verify", "--no-summary", str(rules)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(verified.returncode, 0, verified.stderr)
            gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertFalse(rules.exists())

    def test_integrated_blocks_every_nvidia_module(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            change = gpu_mode.apply_mode("integrated", HYBRID, root)
            text = (root / gpu_mode.MODE_MODPROBE).read_text()
            for module in ("nvidia", "nvidia_drm", "nvidia_modeset", "nvidia_uvm"):
                self.assertIn(f"install {module} /bin/false", text)
            self.assertEqual(change.services, [])

    def test_same_mode_twice_changes_nothing(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            gpu_mode.apply_mode("integrated", HYBRID, root)
            change = gpu_mode.apply_mode("integrated", HYBRID, root)
            self.assertEqual((change.written, change.removed), ([], []))
            self.assertFalse(change.needs_initramfs)

    def test_modes_need_a_hybrid_machine(self):
        with TemporaryDirectory() as t, self.assertRaises(gpu_mode.GpuModeError):
            gpu_mode.apply_mode("nvidia", [ADA], Path(t))
        with TemporaryDirectory() as t, self.assertRaises(gpu_mode.GpuModeError):
            gpu_mode.apply_mode("turbo", HYBRID, Path(t))

    def test_replaces_biglinux_gpu_manager_mode(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            legacy = root / gpu_mode.LEGACY_MODE_FILE
            legacy.parent.mkdir(parents=True)
            for value, expected in (
                ("1", "hybrid"),
                ("11", "nvidia"),
                ("integrated", "integrated"),
            ):
                legacy.write_text(value + "\n")
                self.assertEqual(gpu_mode.read_mode(root), expected)
            gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertFalse(legacy.exists())

    def test_requested_mode_from_cmdline(self):
        cases = {
            ("bdm.gpu=integrated",): "integrated",
            ("bignvidia=3",): "hybrid",
            ("bignvidia=11",): "nvidia",
            ("bignvidia=nvidia",): "nvidia",
            ("bignvidia=99",): None,
            ("quiet",): None,
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                self.assertEqual(gpu_mode.requested_mode(list(args)), expected)

    def test_clear_mode_removes_every_mode_file(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            with_display_managers(root, "lightdm")
            gpu_mode.apply_mode("nvidia", HYBRID, root)
            change = gpu_mode.clear_mode(root)
            self.assertTrue(change.needs_initramfs)
            self.assertIsNone(gpu_mode.read_mode(root))
            self.assertFalse((root / gpu_mode.LIGHTDM_DROPIN).exists())

    def test_mode_files_replaced_whole(self):
        hybrid = [
            PciDevice("0000:00:02.0", "8086", "a7a0", 0x030000),
            PciDevice("0000:01:00.0", "10de", "28a0", 0x030000),
        ]
        with TemporaryDirectory() as t:
            root = Path(t)
            gpu_mode.apply_mode("hybrid", hybrid, root)
            with unittest.mock.patch.object(
                system_files.os, "replace", side_effect=OSError(28, "full")
            ):
                for write in (
                    lambda: gpu_mode.apply_mode("integrated", hybrid, root),
                    lambda: gpu_fallback.persist(root, "black screen"),
                ):
                    with self.subTest(write=write), self.assertRaises(OSError):
                        write()
            self.assertEqual(gpu_mode.read_mode(root), "hybrid")
            self.assertIsNone(gpu_fallback.persisted_reason(root))
            leftovers = [p for p in root.rglob(".*") if p.is_file()]
            self.assertEqual(leftovers, [])
