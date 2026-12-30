# Contributing

Issues and pull requests are welcome. Discuss a change of behavior in an issue first.
Report a security problem privately, with **Report a vulnerability** in the
repository's [Security tab](https://github.com/biglinux/biglinux-driver-manager/security),
never in a public issue.

## Where things are

| Directory | What it holds |
|---|---|
| `big-driver-manager-cli/` | The `big-drivers` command, the core it shares with the window (`core/`), the hardware database (`assets/`), services, pacman hooks and the polkit action |
| `biglinux-driver-manager/` | The GTK window and the notice of a missing driver |
| `pkgbuild/` | One recipe for both packages |
| `tests/` | What concerns both packages |

Each package directory mirrors the installed tree: `usr/bin` becomes `/usr/bin`.

- Everything that decides or changes the system is in `core/`. The window shows it.
- Packages are installed and removed by Pamac, as the person using it. Only live media
  and the installer use pacman.
- What else needs root goes through one command, `big-driver-manager-cli`, which refuses
  a request it does not know. A change to that boundary (`core/privileged.py`,
  `core/target_root.py`, the polkit action, the hooks) needs a test of what it refuses.

## Run it from the source code

Install the packages it depends on, then start the command or the window of the
checkout:

```sh
sudo pacman -S --needed biglinux-driver-manager
git clone https://github.com/biglinux/biglinux-driver-manager.git
cd biglinux-driver-manager
big-driver-manager-cli/usr/bin/big-drivers gpu plan
BDM_CLI_BIN="$PWD/big-driver-manager-cli/usr/bin/big-driver-manager-cli" \
    biglinux-driver-manager/usr/bin/big-driver-manager
```

With `BDM_CLI_BIN` set, what the window asks root to do also runs the command of the
checkout. Without it, and always for the hooks and the boot services, that is the
installed `/usr/bin/big-driver-manager-cli`: to test a change to those, build the package
and install it in a virtual machine.

The window appears in English until a catalog is compiled:

```sh
package=biglinux-driver-manager language=pt_BR
install -d "$package/usr/share/locale/$language/LC_MESSAGES"
msgfmt -o "$package/usr/share/locale/$language/LC_MESSAGES/$package.mo" \
    "$package/locale/$language.po"
```

## Test

```sh
sudo pacman -S --needed python-pytest ruff shellcheck gettext appstream
python -m pytest
ruff check .
ruff format --check .
```

- The tests never install, remove or configure anything: `conftest.py` refuses
  pacman, pkexec, systemctl and the like. The window's tests draw on a private
  display.
- `python -m pytest big-driver-manager-cli/tests` runs one part.
- The graphics driver installation also runs against the real pacman, in a container:

```sh
podman run --rm -v "$PWD/big-driver-manager-cli:/src:ro" \
    docker.io/library/archlinux:latest bash /src/tests/e2e/gpu-flow.sh
```

GitHub runs all of this on each pull request.

## Build the packages

The recipe builds a branch, not the files being edited, so commit first:

```sh
cd pkgbuild
BIGLINUX_GIT_URL="file://$(git rev-parse --show-toplevel)" \
    BIGLINUX_GIT_BRANCH="$(git branch --show-current)" makepkg --syncdeps
```

Install both packages together: the window only accepts the command line of its own
build.

## Texts and translations

Write the text in English inside `_()`, then refresh the catalogs:

```sh
scripts/update-translations.sh
```

It rewrites the template of each package and marks what each language in `locale/*.po`
lacks. The tests refuse an incomplete catalog. A new language needs a catalog in both
packages:

```sh
msginit --locale=ca --input=big-driver-manager-cli/locale/big-driver-manager-cli.pot \
    --output-file=big-driver-manager-cli/locale/ca.po
msginit --locale=ca --input=biglinux-driver-manager/locale/biglinux-driver-manager.pot \
    --output-file=biglinux-driver-manager/locale/ca.po
```

## Add a device

The database is in `big-driver-manager-cli/usr/share/big-driver-manager-cli/assets/`,
one directory for each driver. An id is `vendor:product` in lowercase, as `lsusb` and
`lspci -nn` print it.

| Directory | Files |
|---|---|
| `device-ids/NAME/` | `pkg` (the package), `category`, `description`, and `pci.ids`, `usb.ids` or `sdio.ids` |
| `firmware/PACKAGE/` | `category`, `description`, and a file named like the package with the firmware paths it installs |
| `printer/PACKAGE/`, `scanner/PACKAGE/` | `description`, and `usb.ids` or `usb_vendors.ids` for every model of a brand |

`category` is the page that lists the driver: `wifi`, `ethernet`, `bluetooth`, `dvb`,
`sound`, `webcam`, `touchscreen`, `printer`, `printer3d`, `scanner` or `other`. In
`description`, write what the package drives in one line of English.

Before sending it, check that the package exists:

```sh
big-driver-manager-cli/scripts/check_driver_packages.py
```

A device the kernel already drives does not need an entry. Say in the pull request
which computer or device you tested.

## Send a change

Open the pull request against `main`, with one subject in each commit. The first line of
the message says what the change does, in the imperative and in up to 72 characters;
the body says why, when that is not obvious.

## Release

The maintainers publish both packages with one version, the date of the build:

1. Merge into `main`, with the tests passing.
2. Build into the testing repository. Install the update on a computer with that
   repository and restart it: login screen, window, `big-drivers gpu`.
3. Move the same build to the stable repository.

To go back, install the two previous packages in one command, from the cache or from
the repository:

```sh
sudo pacman -U /var/cache/pacman/pkg/big-driver-manager-cli-VERSION-any.pkg.tar.zst \
    /var/cache/pacman/pkg/biglinux-driver-manager-VERSION-any.pkg.tar.zst
```
