"""What the name of a kernel package tells: its series, flavor and modules."""

import re

# Kernels, without the modules packaged for them (linux618-nvidia). The BigLinux
# metapackages are not here: they hold no kernel of their own.
_KERNEL_RE = re.compile(
    r"linux(?:"
    r"\d*(?:-lts|-rt|-xanmod|-xanmod-lts)?"
    r"|-xanmod(?:-lts)?-x64v\d"
    r"|-(?:hardened|zen|cachyos|cachyos-lts)"
    r"|-big\d+"
    r")"
)

# BigLinux kernels (the big-kernel project) come one package per series, as
# Manjaro's linuxNN: linux-big72, linux-big73, with modules named
# linux-big73-<module> and ``uname -r`` ending in "-big" (7.3.1-1-big).
# "linux-big" is a metapackage that depends on the current series; before the
# series were split it was the 7.2 kernel itself, and a machine not yet updated
# may still have it as one.
BIG_KERNEL = "linux-big"
BIG_KERNEL_RELEASE_SUFFIX = "-big"

# Modules a computer cannot work without when the running kernel uses them
# (display, Wi-Fi, power), as they end a package's name.
_NEEDED_MODULE_RE = re.compile(r"-(nvidia(-\d+xx)?(-open)?|broadcom-wl|bbswitch)")

# The modules packaged for a kernel, as they follow its name.
_MODULE_RE = re.compile(
    r"-(acpi_call|bbswitch|broadcom|headers|ndiswrapper|nvidia|r8168|rtl8723bu"
    r"|tp_smapi|vhba-module|virtualbox|zfs)"
)


def is_kernel(package: str) -> bool:
    return _KERNEL_RE.fullmatch(package) is not None


def is_big_kernel(package: str) -> bool:
    """A BigLinux kernel package: linux-big73, or the pre-split linux-big."""
    return re.fullmatch(r"linux-big\d*", package) is not None


def is_needed_module(suffix: str) -> bool:
    """Whether a kernel without the module *suffix* names ("-nvidia") may leave
    the computer without screen or Wi-Fi."""
    return _NEEDED_MODULE_RE.fullmatch(suffix) is not None


def is_module(suffix: str) -> bool:
    """Whether *suffix*, what follows a kernel's name, is a known module's."""
    return _MODULE_RE.match(suffix) is not None


def package_identity(package: str) -> tuple[str, set[str]]:
    """The series and flavor a kernel package is named for: linux618-rt is
    ("618", {"rt"}), linux-zen ("", {"zen"}), linux-big73 ("73", set())."""
    match = re.fullmatch(r"linux(?:-big)?(\d*)(?:-(.+))?", package)
    if not match:
        return "", {package}
    return match[1], set(match[2].split("-")) if match[2] else set()


def release_identity(release: str) -> tuple[str, set[str]]:
    """The series of a kernel release or version, and the words after it, also
    without their numbers: 6.18.8-1-rt2-MANJARO is ("618", {"rt", "rt2", ...})."""
    series = re.match(r"(\d+)\.(\d+)", release)
    words = release.lower().split("-")[1:]
    return (
        f"{series[1]}{series[2]}" if series else "",
        {*words, *(word.rstrip("0123456789") for word in words)},
    )
