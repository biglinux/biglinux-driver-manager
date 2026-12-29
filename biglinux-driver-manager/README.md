# biglinux-driver-manager

The window of [Big Driver Manager](../README.md): hardware found, drivers, kernels and
Mesa versions, for BigLinux and BigCommunity.

```sh
big-driver-manager
```

- `usr/share/big-driver-manager/main.py` starts the window; `ui/` holds its pages.
- `driver-notice.py` tells the person about a missing driver after login and when a USB
  device is plugged in. `video-problem-dialog.py` explains a session drawn in software
  and repairs it.
- Everything the window knows and does comes from `big-driver-manager-cli`, of the same
  build: it imports that package's `core`, opens Pamac for packages, and asks polkit to
  run the command for what else needs root.

To turn off the notice after login for one account:

```sh
systemctl --user mask big-driver-manager-check.timer
```

[CONTRIBUTING.md](../CONTRIBUTING.md)
says how to run and test it from the source code. License: [GPL-3.0-or-later](LICENSE);
[LICENSE.MIT](LICENSE.MIT) is the notice of the code first published under MIT.
