# Graphics drivers

What `big-drivers gpu` installs, which files it writes and what it does when the
screen stays black: for people who help others and for contributors.

## Which driver a card gets

`big-drivers gpu plan` prints the decision without changing anything;
`--json` gives it to a script.

| Question | Where the answer comes from |
|---|---|
| Which cards | The PCI display controllers in `/sys/bus/pci/devices` |
| Which NVIDIA driver | NVIDIA's own list, `supported-gpus.json` of `nvidia-driver-assistant` |
| Which module package | The `pkgbase` file of each installed kernel: `linux618` takes `linux618-nvidia-open` |
| Which guest tools | `systemd-detect-virt`: VirtualBox, VMware, QEMU and KVM |

NVIDIA has three branches here:

| Branch | Packages | Cards |
|---|---|---|
| `current` | `nvidia-utils` | Every card without a legacy branch in NVIDIA's list, and cards newer than the list |
| `580xx` | `nvidia-580xx-utils` | Legacy branch 580 |
| `470xx` | `nvidia-470xx-utils` | Legacy branch 470. X11 sessions only |

- An older card keeps nouveau, the open source driver.
- A card of the 470 branch keeps nouveau too on a system with a Wayland session and no
  X11 one. `--nvidia-branch 470xx` installs the driver anyway.
- With several NVIDIA cards, the newest branch that drives all of them is taken.
- The open kernel module is used when every card supports it.
- A kernel without a module package in the repositories gets the DKMS driver and its
  headers.
- `--nvidia-branch` chooses another branch, and is refused when that branch does not
  drive the card.

A Broadcom Wi-Fi card that needs `wl` gets `broadcom-wl` in the same way, for every
installed kernel.

## Installing and removing

On an installed system the packages go to Pamac in one transaction, as the person
using it. A pacman hook writes the system files inside it, as root. `gpu install` then
runs `gpu configure`, which also loads the driver.

The install stops before anything changes when:

- the repositories lack the driver or the module of an installed kernel;
- `--free` is asked for while the NVIDIA driver is installed: `gpu remove` comes first;
- the switch to nouveau would break a package that needs the driver, such as CUDA. The
  message names it.

`gpu remove` takes every package of the installed branch and `nvidia-prime`. It leaves
the dependencies nothing else uses, because a kernel can be one of them.

## System files

`gpu configure` makes the files follow the packages. A pacman hook runs it whenever an
NVIDIA driver is installed or removed, by whatever program. An upgrade leaves the files
alone. Another hook enables the services of a virtual machine's guest tools when they are
installed.

| File | Written for |
|---|---|
| `/etc/modules-load.d/big-driver-manager-nvidia.conf` | Loading `nvidia_drm` before the login screen |
| `/etc/modprobe.d/big-driver-manager-nvidia-power.conf`, `/etc/udev/rules.d/80-big-driver-manager-nvidia-power.rules` | Letting the NVIDIA card of a laptop sleep, when the chip can |
| `/etc/big-driver-manager/gpu-mode` | The mode of a laptop with two cards |
| `/etc/modprobe.d/zz-big-driver-manager-gpu-mode.conf` | The `nvidia` and `integrated` modes |
| `/etc/udev/rules.d/81-big-driver-manager-gpu-mode.rules` | The `integrated` mode |
| `big-driver-manager` files of Xorg, LightDM, SDDM and GDM | The `nvidia` mode |

Without an NVIDIA driver it removes these files and those mhwd's NVIDIA profiles left,
and rebuilds the initramfs if one of them was in it.

## Laptops with two cards

`big-drivers gpu mode` chooses which card draws the screen:

- `hybrid`, the default: the integrated card draws the screen. `prime-run` and "launch
  on the discrete graphics card" use the NVIDIA one, which sleeps the rest of the time.
- `nvidia`: the NVIDIA card stays awake and draws X11 sessions and the login screens of
  LightDM, SDDM and GDM. Wayland sessions do not change.
- `integrated`: the NVIDIA modules never load, and a udev rule lets the card power down.

`nvidia` and `integrated` need the NVIDIA driver installed. Without it nouveau drives the
card, as in `hybrid`. A file the mode lacks, such as that of a display manager installed
later, is written at the next boot.

`bdm.gpu=MODE` on the kernel command line asks for a mode on live media.
`biglinux-gpu-manager` still works, as another name for this command.

## When the screen stays black

Two checks watch the start of the system, each acting at most once per boot.

**Before the login screen**, `big-driver-manager-gpu.service` looks for an NVIDIA card
its driver did not take. It then unloads the NVIDIA modules and loads nouveau for this
boot. `module_blacklist=nouveau` on the kernel command line prevents that;
`modprobe.blacklist=nouveau` does not.

mhwd's 390 driver, for the GeForce 400 and 500, takes the same path on a kernel without
its module. When no installed kernel has that module, what mhwd wrote for it is removed.

**After it**, `big-driver-manager-display-check.service` waits up to two minutes for a
login screen or a session, on any graphics card. It also acts when the display manager
itself fails in the first ten minutes.

| Display manager | What happens |
|---|---|
| Plasma Login, SDDM, GDM, greetd | The login screen starts again drawn in software, and so does the session. The driver stays installed. A notice in the session offers the repair |
| LightDM, with the NVIDIA driver | nouveau takes the card, for the next boots too. When the NVIDIA modules cannot be unloaded, the computer restarts once |
| Others | Nothing: the system does not tell their login screen from a black one |

The 470 driver has no Wayland support. On a system without an X11 session, nouveau is
tried before software drawing.

Each result lasts until something could change it:

- software drawing stays for the next three boots, or until the kernel, Mesa or the
  NVIDIA driver is updated;
- nouveau stays until an NVIDIA driver is installed, switched or removed.

Live media remember nothing and never restart.

## Live media and the installer

There pacman runs as root, without questions, since nobody can answer Pamac:

- `big-driver-manager-live.service` installs the drivers from the medium's offline
  repository. `driver=free` on the kernel command line keeps the open source ones. It
  does nothing on media that have mhwd, whose own service installs them.
- `--root DIR` works on another system from outside it, and names the initramfs that
  must be rebuilt there.
- `--no-load` is for inside a chroot of another system: no module is loaded or
  unloaded in the running kernel.

`--root` and `--pmconfig` let pacman run programs of the target as root. Both are
refused unless root alone can change the path, with no symbolic link in it.
`--pmconfig` takes only `/opt/mhwd/pacman-mhwd.conf`.

In a chroot that is not opened from live media, such as an image build, the hooks that
run `gpu configure` change nothing: the cards they would see are the build machine's.

## Beside mhwd

This program replaces mhwd and `mhwd-biglinux`. While mhwd is installed, a pacman hook
teaches it the names of the `linux-big` and `linux-xanmod` kernels. Without it,
`/usr/local/bin/mhwd-gpu` answers the call `nvidia-utils` makes when it is removed.

## Finding what happened

```sh
big-drivers gpu status
journalctl -b -u 'big-driver-manager-*'
```

`gpu status` shows the mode, the NVIDIA branch and the reason of a fallback, and
`big-drivers gpu` the driver of each card. `journalctl -b -1` reads the previous boot.
