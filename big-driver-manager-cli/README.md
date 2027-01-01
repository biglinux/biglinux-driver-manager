# big-driver-manager-cli

The `big-drivers` command, and the core that [Big Driver Manager](../README.md)'s window
runs on: it detects the hardware and decides which drivers, kernels and Mesa packages the
computer needs.

```sh
big-drivers kernel list --installed
big-drivers kernel install linux-big
big-drivers gpu plan
big-drivers mesa plan tkg-stable
```

`big-driver-manager-cli` is the same command, under the name that scripts and services
use. `big-drivers --help` lists the commands; `kernel list`, `kernel obsolete`,
`gpu detect`, `gpu plan`, `gpu status`, `mesa list` and `mesa plan` take `--json`.

## For scripts

`install` and `remove` pass packages to Pamac, as the user who runs them:

```sh
big-driver-manager-cli install -- PACKAGE...
big-driver-manager-cli remove -- PACKAGE...
```

- Pamac shows the transaction and asks. The `-y` of `kernel install`, `kernel remove`
  and `mesa apply` skips only the question of this program.
- Run as root, they refuse, except on live media, where pacman does the work.
- `remove` never takes a package that others need, nor the running kernel.
- The options of `mhwd-kernel` still work: `-l`, `-li`, `-i KERNEL`, `-r KERNEL`.

| Exit code | Meaning |
|---|---|
| `0` | Done |
| `1` | Not done: declined, failed, or stopped by a check, as for the running kernel |
| `2` | Invalid request, or one that does not run as root |
| `77` | Root is needed, and there is no terminal to ask for the password |
| `126`, `127` | The password window was closed, or did not authorize |

## At boot

Three services run without anyone asking: one keeps the graphics card of a laptop in
its mode and replaces an NVIDIA driver that failed, one brings a login screen back when
none appears, and one installs drivers on live media.
[Graphics drivers](../docs/graphics-drivers.md)
explains them.

[CONTRIBUTING.md](../CONTRIBUTING.md)
says how to run and test it from the source code. License:
[GPL-3.0-or-later](LICENSE).
