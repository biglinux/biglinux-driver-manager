# big-driver-manager-cli

The part of [Big Driver Manager](https://github.com/biglinux/biglinux-driver-manager)
that knows the system: hardware detection, the driver database, what drivers,
kernels and Mesa variants to install, and the system setup that needs root.
Packages themselves are installed and removed by Pamac.

---

## How the two packages fit together

```text
biglinux-driver-manager      the GTK interface (ui/, utils/, icons, notifications)
        │  imports core/ from /usr/share/big-driver-manager-cli
        │  pamac-installer PKG... --remove PKG...  every package change, as the user
        │  pkexec big-driver-manager-cli <verb>    the rest that needs root
        ▼
big-driver-manager-cli       core/, assets/ (device IDs, firmware, printers,
                             scanners, Mesa variants), the device-ID cache
```

Every package change the interface starts opens `pamac-installer` for one
transaction, never with an option that answers for the user: Pamac reviews it,
asks what it needs and authenticates through its own service. The interface
reports success only for exit status 0 (applied); 1 means cancelled, refused
or failed. What else needs root (`gpu configure`, and
`gpu install` on live media) goes through one of the verbs below, with its own
polkit action (`br.com.biglinux.drivermanager.cli`), and the command line
refuses anything it does not know. The live session and the installer, already
root, use the same command.

## big-drivers, from the terminal

`big-drivers` is the same program under a name meant for people
(`big-driver-manager` opens the graphical interface):

```bash
big-drivers kernel list                 # kernels in the repositories, installed ones marked
big-drivers kernel list --installed [--json]
big-drivers kernel install linux-big    # + headers + the modules the running kernel uses
big-drivers kernel remove linux612      # + its modules; never the running kernel
big-drivers kernel obsolete             # installed kernels that left the repositories
big-drivers gpu                         # graphics cards and their drivers
big-drivers gpu install                 # the drivers this machine needs
```

- `kernel install` does what the interface does: the kernel, its headers and,
  for every module package of the running kernel (NVIDIA, Broadcom Wi-Fi,
  VirtualBox...), the same module for the new kernel. linux-big is not offered
  while a module the machine needs is missing for it, or still being published.
  For any other kernel it names the missing NVIDIA, Broadcom Wi-Fi or bbswitch
  module before asking, unless DKMS builds that driver.
- It shows what it will do and asks first (`-y`/`--yes` skips the question;
  without a terminal it does nothing unless given `--yes`). Every refusal
  (the running kernel, the only kernel, a kernel installed without a package,
  a kernel not in the repositories, linux-big without its modules) comes
  before anything runs.
- Then `pamac install` or `pamac remove` runs as the calling user: Pamac shows
  the transaction and asks its own questions in the terminal, `--yes` or not.
  As root (sudo, pkexec) nothing goes to Pamac: the request stops with exit
  code `2`, since polkit keeps an authorization for a few minutes and Pamac
  run as root would take its answers from whoever started the request.
- What needs root without Pamac (`gpu configure`, `gpu mode`) asks for the
  password through pkexec (polkit), in the terminal.
- mhwd-kernel's options keep working: `big-drivers -li`, `-l`, `-i NAME`,
  `-r NAME`.
- Colours and emphasis only on a terminal: pipes, the interface and the journal
  get plain text. `--no-color`, `--color=never|always` or `NO_COLOR=1` change it.
- Messages, help and the polkit prompt are translated (`locale/*.po`, domain
  `big-driver-manager-cli`). After changing a message, run
  `scripts/update-translations.sh`: it refreshes the template, merges the
  catalogs, compiles the `.mo` files and the polkit policy's translations.

## Usage

The generic package verbs are for scripts and compatibility. They run Pamac
as the calling user, which shows the transaction, asks and authenticates;
`mhwd` runs as root, through pkexec when needed:

```bash
big-driver-manager-cli install [--reinstall] -- PACKAGE...
big-driver-manager-cli remove  [--recursive] -- PACKAGE...
big-driver-manager-cli mhwd install|remove pci|usb CONFIG [--force]
```

| Verb | Pamac |
|---|---|
| `install` | `pamac install` |
| `install --reinstall` | `pamac reinstall` |
| `remove` | `pamac remove --unneeded --no-orphans` |
| `remove --recursive` | `pamac remove --unneeded --recursive` |

Pamac's `remove` takes everything that depends on the packages with them,
the whole desktop when the package is `mesa`. Both forms pass `--unneeded`,
so Pamac leaves a package that others need; the verb then names it and
exits `1`. Without `--recursive`, `--no-orphans` keeps the dependencies the
removal frees even when Pamac's preferences remove them.

As root on live media, where nobody is there to answer Pamac, both verbs run
pacman instead (`-S --noconfirm --needed`, `-S --noconfirm`, `-R --noconfirm`,
`-Rns --noconfirm`; no cascade form). As root anywhere else both verbs refuse
with exit code `2` before running anything, as every request for Pamac does.
`remove` refuses the running kernel's package, as `kernel remove` does.

Exit codes: `0` applied, `1` declined in Pamac or failed, `2` invalid
request, `77` no root and no terminal to ask for the password in. Through
pkexec, `126` means the password prompt was dismissed and `127` not
authorized; `mhwd` returns its own.

## Mesa variants

```bash
big-driver-manager-cli mesa list [--json]              # the variants, the one in use marked
big-driver-manager-cli mesa plan VARIANT [--json]      # the packages a switch hands to Pamac
big-driver-manager-cli mesa apply VARIANT [--yes]      # stable | big | tkg-stable | tkg-git | amber
```

The variants are described in `assets/mesa_drivers.json`. `apply` shows the
variant's packages, asks (`--yes` skips this question only) and runs
`pamac install` with them as the calling user: Pamac finds what they replace,
shows the whole transaction and asks before anything changes. Nothing of the
old variant is removed by this program, and never in cascade. The variant's
32-bit package is left out on a system without 32-bit Mesa whose repositories
lack it. Afterwards the variant in use must be the one asked for, or `apply`
reports the switch as failed. The interface does the same through
`pamac-installer`.

## Graphics drivers (replaces mhwd and mhwd-biglinux)

```bash
big-driver-manager-cli gpu detect [--json]           # display controllers, kernels, VM
big-driver-manager-cli gpu plan   [--free] [--json]  # what install would do
big-driver-manager-cli gpu install [--free | --from-cmdline] [--nvidia-branch current|580xx|470xx]
                                   [--root DIR] [--pmconfig FILE] [--no-load]
big-driver-manager-cli gpu remove                 # the NVIDIA proprietary driver, through Pamac
big-driver-manager-cli gpu configure              # system files for the installed driver (root)
big-driver-manager-cli gpu mode hybrid|nvidia|integrated
big-driver-manager-cli gpu status [--json]
big-driver-manager-cli gpu check                  # pacman hook after a kernel install
```

What `install` decides, and from where:

| Question | Answer from |
|---|---|
| Which GPUs | `/sys/bus/pci/devices`, PCI class 0x03xx, by vendor ID |
| Which NVIDIA driver | NVIDIA's `supported-gpus.json` (nvidia-driver-assistant): no legacy branch → current driver with the open module; `580.xx` → `nvidia-580xx`; `470.xx` → `nvidia-470xx` (X11 only), or nouveau when the target has a Wayland session and no X11 one (a `wayland-sessions/*.desktop` entry and no `xsessions/*.desktop` one under `usr/local/share` or `usr/share`, dangling links left out) unless `--nvidia-branch 470xx` asks for it; older → nouveau. Several chips: the oldest branch, open module only if all support it |
| Which module package | every installed kernel's `pkgbase` → `<pkgbase>-nvidia[-open\|-580xx\|-470xx]`; a kernel without one gets the `-dkms` driver and its headers. linux-big, linux-xanmod, linux-xanmod-lts and linuxNN(-comm) need nothing special |
| Hybrid laptop | `nvidia-prime`, `switcheroo-control`; RTD3 power management when the chip supports it |
| Virtual machine | VirtualBox, VMware or QEMU/KVM guest tools and their services |
| Broadcom wl Wi-Fi | `<pkgbase>-broadcom-wl` per kernel |

On an installed system, `install` hands the plan's packages to Pamac in one
transaction (`pamac install PKG... --remove OLD...`, as the calling user; the
interface opens `pamac-installer` with the same packages), and only once Pamac
applied it runs `gpu configure` as root, which also loads the module.

`remove` hands `pamac remove --no-orphans` every package of the installed NVIDIA
branch, plus `nvidia-prime`, and needs nothing after it; live media remove them
with `pacman -Rn`. Neither removes the dependencies left unused: a kernel
installed as one would go with its module package. `install --free` refuses
while the proprietary NVIDIA driver is installed: its module would still load at
the next boot, so `remove` comes first.

`gpu plan --json` gives what both need: `install`, `replace` (the installed
NVIDIA packages the plan does not keep: another branch, the other module
flavour, or the whole driver, with `nvidia-prime` and the branch's packages that
depend on it, when nouveau takes its place), `missing` (driver packages the
repositories lack, which stop the install before Pamac runs), `blocked` (other
packages that removing `replace` would break, which stop the switch to nouveau;
null when pacman cannot tell) and `services`.

The switch to nouveau removes nothing when another package still needs the
driver (CUDA): `pacman -Rp` decides, and the error names it. On live media
nouveau then takes the card right away, with modesetting even when the boot
entry set `nouveau.modeset=0`; an installed system loads it at the next boot.

`--root DIR` changes another system from outside it: every file under `DIR`
resolves as a chroot into it would see it, so a symbolic link never leads out
of it, and the initramfs of `DIR` is that system's to rebuild, which `install`
names when its files changed.

`--no-load` is for inside a chroot of another system (`manjaro-chroot /mnt
big-driver-manager-cli gpu install --no-load`): pacman installs, the files
follow, the initramfs is rebuilt inside, and no module is loaded or unloaded
in the running kernel.

`configure` makes the system files match the installed packages. With an
NVIDIA branch installed it writes that branch's files, clears the persisted
nouveau fallback, loads the module (unless the mode is `integrated`), checks
that the card took it and enables the plan's services.

With none installed it removes the NVIDIA files, what mhwd's NVIDIA profiles
wrote (its `mhwd-gpu.conf` blacklists nouveau and drm, its Xorg file forces the
NVIDIA driver; nothing while an NVIDIA driver, mhwd's 390xx included, is still
installed), the GPU mode and the fallback, rebuilds the initramfs (not on live
media) and enables the plan's services (the virtual machine tools,
switcheroo-control). With a branch installed and no NVIDIA card (CUDA, an
external GPU unplugged) it changes nothing. It loads only the drivers whose
module the running kernel has (`modinfo`): without `wl`, the open Broadcom
drivers stay loaded.

`big-driver-manager-nvidia.hook` runs `gpu configure` without loading the
module after any transaction that installs or removes an NVIDIA userspace
package, whoever made it (Pamac, pacman): the files follow the packages even
when the user changed the driver in Pamac or dismissed the password prompt
after it.

Upgrades leave the files and a persisted nouveau fallback alone. The
pacman transactions of a switch this program runs itself (live media, the
installer) skip it: the switch removes the old branch before installing the
new one, and sets the files up after both.

Inside a chroot (`systemd-detect-virt --chroot`), such as an image build, it
changes nothing and says so: the cards it would see are the build host's. A
chroot opened from this program's live media (the installer's mhwd job, a rescue
chroot) runs on the target machine and is set up as usual. Transactions mhwd
makes run it like any other.

On live media and with `--root` or `--pmconfig` (the installer), `install`
runs pacman as root: choosing another NVIDIA branch (or the other
module flavour) removes the installed one's packages without dependency
checks -- the new branch provides `nvidia-utils` again in the next step --
only after every new package was found in the repositories, and restores them
from the cache if the installation fails.

`--root` and `--pmconfig` are for the live session and the installer. pacman
runs install scriptlets inside `--root`, as root, so both are honoured only when
they belong to root alone: named without a symbolic link or `..`, on a mount
that honours setuid bits (not removable media or FUSE), every directory above
them owned by root, and the target and its `etc`, `usr`, `usr/bin`, `usr/lib`
(the configuration file and its directory) owned by root and not group/other
writable. `--pmconfig` accepts only the live medium's
`/opt/mhwd/pacman-mhwd.conf`. A tree or repository a user prepared is refused,
whoever runs the command.

GPU modes on an integrated + NVIDIA machine: `hybrid` (default: the integrated
GPU drives the screen, NVIDIA on demand and asleep otherwise), `nvidia` (NVIDIA
stays awake and is the Xorg primary GPU; the greeter of LightDM, SDDM or GDM and
X11 sessions get the xrandr PRIME setup, Wayland is unaffected), `integrated`
(NVIDIA modules never load). `biglinux-gpu-manager` is kept as a compatibility
command.

Services: `big-driver-manager-gpu.service` runs `gpu boot` before the display
manager; `big-driver-manager-live.service` installs the drivers on live media
from `/opt/mhwd/pacman-mhwd.conf`, honouring `driver=free|nonfree` and
`bdm.gpu=MODE` (or the older `bignvidia=`) on the kernel command line.

While mhwd is still installed (BigLinux media keep mhwd-live and the mhwdcfg
installer job), `big-driver-manager-mhwd-compat.hook` keeps patching mhwd's
kernel list for linux-big and linux-xanmod, as mhwd-biglinux did, and
`big-driver-manager-live.service` stays out of the way of mhwd-live.

Without mhwd, `/usr/local/bin/mhwd-gpu` answers the `mhwd-gpu --check` that
`nvidia-utils` runs when it is installed or removed; with mhwd it hands every
call to `/usr/bin/mhwd-gpu`.

If the proprietary driver does not come up -- its install failed in the live
session, or the module loaded but left an NVIDIA card without a driver -- the
NVIDIA modules are unloaded and nouveau (Mesa's NVIDIA driver) is loaded before
the display manager starts, instead of a black screen. This runs after `gpu
install` on the running system and in `gpu boot` on every boot; the reason is
kept in `/run/big-driver-manager/nvidia-fallback` and shown by `gpu status`.
It needs nouveau to be loadable: `modprobe.blacklist=nouveau` (and modprobe.d)
allow an explicit load, `module_blacklist=nouveau` does not.

A driver can also take the card and the display still never come up (the
compositor or the greeter fails with it), with any GPU. Two guards notice it,
at most once per boot: `big-driver-manager-display-check.service` waits up to
2 minutes after the display manager for a login screen or session in logind,
and drop-ins add `OnFailure=big-driver-manager-display-failed.service` to
Plasma Login, GDM, SDDM, greetd and LightDM.

- Plasma Login, GDM, SDDM and greetd start their login screen again drawn in
  software (Mesa's llvmpipe), whatever the GPU: the driver stays installed and
  loaded, and the session after that login screen is drawn in software too,
  with a notice that opens the Driver Manager. The next 3 boots with the same
  kernel, Mesa and NVIDIA versions start in software straight away
  (`/usr/lib/big-driver-manager/safe-video-versions`); an update of any of
  them, or installing a driver, gives the driver its chance again.
- Other display managers (LightDM) do not read those settings: there only the
  NVIDIA proprietary driver is blamed, and the card moves to nouveau. On an
  installed system the next boots use nouveau too (modprobe.d blocks the
  NVIDIA modules, modules-load.d loads nouveau, the reason is in
  `/var/lib/big-driver-manager/nvidia-fallback`) until the NVIDIA driver is
  installed, switched or removed again.

  When the NVIDIA modules cannot be unloaded right away (the console holds
  nvidia_drm's framebuffer), that block is kept and the system restarts once,
  whether or not nouveau can drive the card. When they are unloaded and nouveau
  does not bind, the login screen starts again on another GPU a monitor is
  connected to, for the next boots too; without one, the NVIDIA driver is loaded
  back and no block stays. In the live session nothing persists and it never
  restarts. Later boots depend on the block being written and the initramfs
  rebuilt; a failure of either is in the journal.
- An NVIDIA driver without Wayland support (470xx) where no X11 session is
  installed starts no login screen, in software or not: under Plasma Login, GDM,
  SDDM and greetd nouveau gets the card first, once per boot, as under LightDM.
  Only when nouveau does not bind is the NVIDIA driver loaded back and the login
  screen started again in software.

A pacman hook (`big-driver-manager-kernel.hook`) runs `gpu check` whenever a
kernel is installed or upgraded: on machines using the NVIDIA proprietary
driver it names the module package the new kernel still lacks (pacman cannot
install it from inside its own transaction).

## Development

This directory and the interface's (`../biglinux-driver-manager`) share one
repository and one PKGBUILD; the interface finds the core here (or in
`$BDM_CLI_DIR`, or the installed path).

```bash
python -m pytest
ruff check . && ruff format --check .
```

End to end against the real pacman, in a throwaway container (never on a real
system -- it installs and removes packages):

```bash
docker run --rm -v "$PWD":/src:ro \
    -v /usr/share/nvidia-driver-assistant/supported-gpus:/nvda:ro \
    manjarolinux/base:latest bash /src/tests/e2e/gpu-flow.sh
```

### Building and publishing

Build the package with [gitrepo](https://github.com/big-comm/gitrepo), choosing
**BigLinux** as the destination. To test locally:

```bash
cd ../pkgbuild && makepkg -si   # builds both packages
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
