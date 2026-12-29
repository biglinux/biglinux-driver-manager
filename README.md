# Big Driver Manager (biglinux-driver-manager)

Finds the hardware in a computer and installs the drivers, kernels and Mesa versions it needs.

![Home page recommending one more package for this computer, with the kinds of device listed on the left](docs/screenshots/home.png)

- Installs the NVIDIA driver the card supports, with the module for every installed kernel.
- Installs a kernel together with its headers and the modules the computer uses, and says which old kernels no longer receive updates.
- Switches between Mesa variants, the driver of AMD and Intel cards and of NVIDIA ones without the proprietary driver.
- Offers drivers and firmware for Wi-Fi, Ethernet, Bluetooth, printers, scanners, webcams and TV tuners, and says so when a device without its driver is plugged in.
- Brings up a login screen drawn in software when a graphics driver leaves the screen black.

It is made for [BigLinux](https://www.biglinux.com.br/) and BigCommunity and speaks 30 languages.

## Install

BigLinux and BigCommunity have it in their repositories:

```sh
sudo pacman -S biglinux-driver-manager
```

That installs two packages of the same version:

| Package | What it is |
|---|---|
| [`biglinux-driver-manager`](biglinux-driver-manager/README.md) | The window and the notice of a missing driver |
| [`big-driver-manager-cli`](big-driver-manager-cli/README.md) | The `big-drivers` command, the hardware database and the services that run at boot. It works without a desktop |

Both need the Pamac those repositories have, which provides `pamac-core`; Manjaro's
own does not.

## Use

Open **Hardware Management** in BigLinux's Control Center or, without it, in the
applications menu. The first page shows what the hardware of the computer still needs.
The others hold the kernels, the graphics drivers with the Mesa variants, and the
drivers of each kind of device.

![Kernel page with the kernel in use, Secure Boot and the installed kernels](docs/screenshots/kernel.png)

Every package change opens Pamac, which shows the whole transaction and asks for
confirmation and for the password. Closing it there changes nothing.

A driver marked **AUR** is not in the repositories: Pamac builds it on your computer
from files the distribution does not review.

### In the terminal

`big-drivers` does the same work:

```sh
big-drivers kernel list
big-drivers kernel install linux-big
big-drivers kernel remove linux612
big-drivers gpu
big-drivers gpu install
big-drivers gpu mode hybrid
big-drivers mesa list
big-drivers mesa apply tkg-stable
```

It shows what it will do and asks before starting; Pamac then asks its own questions
in the terminal. `big-drivers --help` lists every command, and `--help` after a
command explains it.

### Mesa variants

| Variant | Package | For |
|---|---|---|
| Stable | `mesa` | Everyday use. Recommended |
| BigLinux | `mesa-big` | The latest release, built by BigLinux |
| Performance | `mesa-tkg-stable` | Games, with extra optimizations |
| Development | `mesa-tkg-git` | Testing the latest source code |
| Legacy | `mesa-amber` | Very old graphics cards, up to OpenGL 2.1 |

## Help

Report a problem at
[github.com/biglinux/biglinux-driver-manager/issues](https://github.com/biglinux/biglinux-driver-manager/issues)
with the output of `big-drivers gpu` and, for a black screen, of
`journalctl -b -1 -u 'big-driver-manager-*'`, the messages of the previous boot.

[Graphics drivers](docs/graphics-drivers.md) explains which driver each card gets,
the modes of a laptop with two graphics cards and what happens when the screen stays
black.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) says how to run it from the source code, test a
change, translate, and add a device.

## License

[GPL-3.0-or-later](biglinux-driver-manager/LICENSE). Parts of the window were first
published under the [MIT license](biglinux-driver-manager/LICENSE.MIT).
