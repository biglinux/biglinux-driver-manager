<p align="center">
  <img src="usr/share/icons/hicolor/scalable/apps/big-driver-manager.svg" alt="Big Driver Manager" width="128" height="128">
</p>

<h1 align="center">Big Driver Manager</h1>

<p align="center">
  A modern graphical tool for managing Linux kernels and Mesa video drivers on Arch-based systems.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/GTK-4.0-4A86CF?logo=gtk&logoColor=white" alt="GTK 4.0">
  <img src="https://img.shields.io/badge/Adwaita-1.0-4A86CF" alt="Adwaita">
  <img src="https://img.shields.io/badge/Platform-Arch%20Linux-1793D1?logo=archlinux&logoColor=white" alt="Arch Linux">
  <img src="https://img.shields.io/badge/Translations-30%20languages-green" alt="30 Languages">
</p>

---

## Overview

**Big Driver Manager** is a GTK4/Adwaita desktop application designed for [BigLinux](https://www.biglinux.com.br/) and other Arch-based distributions. It provides an intuitive graphical interface for two critical system management tasks:

- **Kernel Management**: install, remove, and switch between available Linux kernels with full visibility into version, type (LTS, RT, Xanmod), and current usage status.
- **Mesa Video Driver Management**: switch between Mesa driver variants (Stable, BigLinux, TKG-Stable, TKG-Git, Amber) through Pamac, with clear risk descriptions.

## Screenshots

> *Application uses system accent colors and follows GNOME/Adwaita design guidelines.*

## Features

### Kernel Management
- View all installed kernels with version details
- Identify the currently running kernel at a glance
- Browse and install available kernels from the repository
- Safely remove unused kernels with confirmation dialogs
- Badge indicators for **LTS**, **RT**, and **In Use** status

### Mesa Video Driver Management
- Switch between five Mesa driver variants:
  - **Stable**: official Mesa release (Recommended)
  - **BigLinux**: the latest Mesa release, built by BigLinux with its own LLVM
  - **Amber**: classic OpenGL for legacy hardware
  - **TKG-Stable**: custom performance-patched build
  - **TKG-Git**: bleeding-edge development version
- Pamac shows what the new variant replaces before anything changes
- Clear risk labels: *Recommended*, *New*, *Legacy*, *Performance*, *DEV*

### User Experience
- Modern GTK4/Adwaita interface with dark theme support
- Asynchronous data loading with spinner indicators
- Real-time terminal output during operations

### Internationalization
- Full translation support via GNU gettext
- **30 languages** included: Belarusian, Bulgarian, Czech, Danish, German, Greek, Spanish, Estonian, Finnish, French, Hebrew, Croatian, Hungarian, Icelandic, Italian, Japanese, Korean, Norwegian Bokmål, Dutch, Polish, Portuguese, Brazilian Portuguese, Romanian, Russian, Slovak, Swedish, Turkish, Ukrainian, Simplified Chinese and Traditional Chinese

## Architecture

The interface only draws. Detection, the driver database and everything that
changes the system live in [big-driver-manager-cli](../big-driver-manager-cli/README.md),
in this repository, which this package depends on: `core/` is imported from
`/usr/share/big-driver-manager-cli`. Every package change opens
`pamac-installer` as the user, for one transaction that Pamac reviews and
confirms; what else needs root runs as `pkexec big-driver-manager-cli <verb>`.

```
usr/share/big-driver-manager/
├── main.py                  # Application entry point
├── core_path.py             # Finds the core shipped by big-driver-manager-cli
├── ui/
│   ├── application.py       # Adw.Application subclass
│   ├── window.py            # Main window with sidebar navigation
│   ├── base_page.py         # Base page with shared UI patterns
│   ├── kernel_page.py       # Kernel management interface
│   ├── mesa_page.py         # Mesa driver management interface
│   └── progress_dialog.py   # Operation progress dialog
├── utils/
│   ├── i18n.py              # Internationalization setup
│   └── ui_constants.py      # Window and icon sizes
└── assets/
    ├── css/style.css        # Application stylesheet
    ├── icons/
    └── illustrations/
```

## Requirements

| Dependency | Version | Purpose |
|---|---|---|
| Python | ≥ 3.10 | Runtime |
| GTK | 4.0 | UI toolkit |
| libadwaita | ≥ 1.0 | Adwaita widgets and styling |
| big-driver-manager-cli | — | Hardware detection, driver database and every system change |

### Python Packages

- `PyGObject` — GObject Introspection bindings for GTK4 and Adwaita

## Installation

### From BigLinux Repository

```bash
sudo pacman -S biglinux-driver-manager
```

### From Source

```bash
# Clone the repository
git clone https://github.com/biglinux/biglinux-driver-manager.git
cd biglinux-driver-manager/biglinux-driver-manager

# Run directly (requires dependencies installed). The core comes from
# big-driver-manager-cli: installed, the directory next to this one,
# or pointed at with BDM_CLI_DIR=/path/to/usr/share/big-driver-manager-cli
python usr/share/big-driver-manager/main.py
```

The interface also runs the command line (`gpu plan`, and `gpu configure`
through pkexec), by default the installed `/usr/bin/big-driver-manager-cli`.
With a core from a checkout, run that checkout's command line as well, or
the installed one imports a core it does not match:

```bash
cli=$PWD/../big-driver-manager-cli
BDM_CLI_DIR=$cli/usr/share/big-driver-manager-cli \
BDM_CLI_BIN=$cli/usr/bin/big-driver-manager-cli \
    python usr/share/big-driver-manager/main.py
```

As root the command line never reads `BDM_CLI_DIR` and loads the installed
core, so what runs through pkexec (`gpu configure`) is the installed code:
test those steps on an installed build.
The interface's own messages come from the checkout's compiled catalogs
(`usr/share/locale`). The core's come from the installed ones
(`/usr/share/locale`), so messages added to it in the checkout read in English
until a build is installed; `BDM_LOCALE_DIR` points it at the checkout's
(`$cli/usr/share/locale`).

### Building the Package

```bash
cd ../pkgbuild
makepkg -si   # builds big-driver-manager-cli and the interface
```

## Usage

Open **Hardware Management** (the name follows your language) from your
application menu, or run it from a terminal:

```bash
big-driver-manager
```

> **Note:** Every package change opens Pamac's window, which shows the transaction, asks before applying it and authenticates through its own service. Setting up an NVIDIA driver afterwards asks for administrator rights through `pkexec big-driver-manager-cli`, never for pacman itself.

## Translation

Translation files are located in the `locale/` directory. To contribute a new translation:

1. Copy the template file:
   ```bash
   cp locale/biglinux-driver-manager.pot locale/<lang_code>.po
   ```
2. Translate the `msgstr` entries in the new `.po` file
3. Compile the translation:
   ```bash
   mkdir -p usr/share/locale/<lang_code>/LC_MESSAGES
   msgfmt locale/<lang_code>.po -o usr/share/locale/<lang_code>/LC_MESSAGES/biglinux-driver-manager.mo
   ```

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/my-feature`)
3. Commit your changes (`git commit -m 'Add my feature'`)
4. Push to the branch (`git push origin feature/my-feature`)
5. Open a Pull Request

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.

## Credits

Developed by the [BigLinux Team](https://www.biglinux.com.br/) and the [Community Big](https://github.com/communitybig) contributors.

<p align="center">
  <sub>Made with ❤️ for the BigLinux community</sub>
</p>
