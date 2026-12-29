#!/bin/bash
# End-to-end test of 'big-drivers gpu' against the real pacman, in a throwaway
# Arch container. Fake packages with the real names and the real conflict
# shapes come from an offline repository laid out like the live medium's
# /opt/mhwd; a fake sysfs describes an Intel + NVIDIA RTX 4060 laptop. Pamac,
# which removes the driver on an installed system, is not in the container:
# pacman stands in for it.
#
#   podman run --rm -v "$PWD/big-driver-manager-cli:/src:ro" \
#       docker.io/library/archlinux:latest bash /src/tests/e2e/gpu-flow.sh
#
# It installs and removes packages as root, so it refuses to run elsewhere.
if [[ ! -e /.dockerenv && ! -e /run/.containerenv ]]; then
    echo "containers only" >&2
    exit 1
fi
set -uo pipefail

work=$(mktemp -d)
chmod 755 "$work"
log=$work/log
failed=0

# Reports the command before it: "command; expect 'what it proves'".
expect() {
    if (($? == 0)); then
        echo "OK   $1"
    else
        echo "FAIL $1"
        failed=1
        [[ ! -s $log ]] || tail -8 "$log"
    fi
}

if ! pacman -Syu --noconfirm --needed python pciutils usbutils fakeroot debugedit &>"$log"; then
    tail "$log"
    exit 2
fi

export BDM_TEST=1 BDM_SYS_ROOT=$work/sys BDM_SUPPORTED_GPUS=$work/supported-gpus.json
cli=(python3 "$(realpath "$(dirname "$0")/../..")/usr/bin/big-drivers")
kver=7.2.11-2-big

# An Intel GPU and an RTX 4060 Laptop (Ada: current driver, open module).
fake_device() { # slot vendor device
    local dir=$BDM_SYS_ROOT/bus/pci/devices/$1
    mkdir -p "$dir"
    echo "0x$2" >"$dir/vendor"
    echo "0x$3" >"$dir/device"
    echo 0x030000 >"$dir/class"
}
fake_device 0000:00:02.0 8086 a7a0
echo 1 >"$BDM_SYS_ROOT/bus/pci/devices/0000:00:02.0/boot_vga"
fake_device 0000:01:00.0 10de 28a0

# Its entry in NVIDIA's own list.
cat >"$BDM_SUPPORTED_GPUS" <<'EOF'
{"chips": [{"devid": "0x28A0", "name": "NVIDIA GeForce RTX 4060 Laptop GPU",
            "features": ["runtimepm", "kernelopen", "gsp_proprietary_supported"]}]}
EOF

fake_kernel() { # root
    mkdir -p "$1/usr/lib/modules/$kver"
    touch "$1/usr/lib/modules/$kver/vmlinuz"
    echo linux-big >"$1/usr/lib/modules/$kver/pkgbase"
}
fake_kernel ""
printf '#!/bin/sh\necho "[stub] mkinitcpio $*"\n' >/usr/bin/mkinitcpio
chmod +x /usr/bin/mkinitcpio
# gpu install loads only a module modinfo finds for the running kernel, the
# host's here. A link to kmod, like modprobe: replaced, not written through.
rm -f /usr/bin/modinfo
printf '#!/bin/sh\nexit 0\n' >/usr/bin/modinfo
chmod +x /usr/bin/modinfo

repository=/opt/mhwd/pkg
useradd -m builder
install -d "$repository"
install -d -o builder "$work/build"
printf '[Unit]\nDescription=fake\n[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=graphical.target\n' >"$work/unit"

fake_package() { # name provides conflicts depends file
    local dir=$work/build/$1
    install -d -o builder "$dir"
    cat >"$dir/PKGBUILD" <<EOF
pkgname=$1; pkgver=1; pkgrel=1; arch=(any); options=(!strip !debug)
provides=($2); conflicts=($3); depends=($4)
package() { install -Dm644 "$work/unit" "\$pkgdir/$5"; }
EOF
    su builder -c "cd '$dir' && PKGEXT=.pkg.tar makepkg -fd" &>"$log" &&
        cp "$dir"/*.pkg.tar "$repository/"
    expect "fake $1"
}
fake_package nvidia-utils nvidia-utils=615 "" "" usr/lib/libnvidia-fake.so
fake_package nvidia-settings "" "" nvidia-utils usr/bin/nvidia-settings
fake_package linux-big-nvidia-open NVIDIA-MODULE "" "" usr/lib/modules/$kver/extramodules/nvidia.ko
fake_package nvidia-580xx-utils nvidia-utils=580 "" "" usr/lib/libnvidia-fake.so
fake_package nvidia-580xx-settings nvidia-settings=580 nvidia-settings nvidia-utils usr/bin/nvidia-settings
fake_package linux-big-nvidia-580xx-open NVIDIA-MODULE "" "" usr/lib/modules/$kver/extramodules/nvidia.ko
fake_package nvidia-prime "" "" nvidia-utils usr/bin/prime-run
fake_package switcheroo-control "" "" "" usr/lib/systemd/system/switcheroo-control.service
fake_package mesa "" "" "" usr/lib/libgallium-fake.so
fake_package linux612 "" "" "" usr/lib/modules/6.12.1-1-MANJARO/vmlinuz
repo-add -q "$repository/mhwd.db.tar.gz" "$repository"/*.pkg.tar
printf '[options]\nArchitecture = auto\nSigLevel = Never\n[mhwd]\nServer = file://%s\n' \
    "$repository" >/opt/mhwd/pacman-mhwd.conf
offline=(--pmconfig /opt/mhwd/pacman-mhwd.conf)

echo "== install: the recommended branch"
"${cli[@]}" gpu install "${offline[@]}" &>"$log"
expect "install"
pacman -Q nvidia-utils linux-big-nvidia-open nvidia-settings nvidia-prime switcheroo-control >/dev/null
expect "current branch with the open module, prime and switcheroo"
[[ -f /etc/modules-load.d/big-driver-manager-nvidia.conf ]]
expect "module loaded at boot"
[[ -f /etc/udev/rules.d/80-big-driver-manager-nvidia-power.rules &&
    -f /etc/modprobe.d/big-driver-manager-nvidia-power.conf ]]
expect "runtime power management (Ada has it)"
[[ -e /etc/systemd/system/graphical.target.wants/switcheroo-control.service ]]
expect "switcheroo enabled"
[[ -f /var/lib/pacman/sync/mhwd.db ]]
expect "offline repository synced"
grep -q '^\$ modprobe nvidia_drm' "$log"
expect "driver loaded right after the install"
# The fake card never gets a driver here: the black screen case.
grep -q 'falling back to nouveau' "$log" && grep -q '^\$ modprobe nouveau' "$log"
expect "a card without a driver falls back to nouveau"
grep -q 'did not take the GPU' /run/big-driver-manager/nvidia-fallback
expect "fallback reason recorded"
[[ $("${cli[@]}" gpu status --json) == *'did not take the GPU'* ]]
expect "status shows the fallback"

echo "== switch to 580xx: file conflicts with the installed branch"
"${cli[@]}" gpu install --nvidia-branch 580xx "${offline[@]}" &>"$log"
expect "switch"
pacman -Q nvidia-580xx-utils nvidia-580xx-settings linux-big-nvidia-580xx-open >/dev/null
expect "580xx with the open module"
! grep -qxE 'nvidia-utils|linux-big-nvidia-open|nvidia-settings' <<<"$(pacman -Qq)"
expect "current branch removed"
pacman -Q nvidia-prime >/dev/null && pacman -T nvidia-utils >/dev/null
expect "nvidia-prime kept, its dependency satisfied"

echo "== a branch the card does not support"
"${cli[@]}" gpu install --nvidia-branch 470xx "${offline[@]}" &>"$log"
(($? == 2))
expect "470xx refused for Ada"
pacman -Q nvidia-580xx-utils >/dev/null
expect "nothing touched"

echo "== modes"
mkdir -p /etc/lightdm
"${cli[@]}" gpu mode nvidia &>"$log"
expect "mode nvidia"
xorg=/etc/X11/xorg.conf.d/99-big-driver-manager-nvidia-primary.conf
lightdm=/etc/lightdm/lightdm.conf.d/zz-big-driver-manager-prime.conf
grep -q 0x00 /etc/modprobe.d/zz-big-driver-manager-gpu-mode.conf && [[ -f $xorg && -f $lightdm ]]
expect "files for modprobe, Xorg and LightDM"
grep -q 'stub. mkinitcpio -P' "$log"
expect "initramfs rebuilt"
"${cli[@]}" gpu mode hybrid &>"$log" && [[ ! -e $xorg && ! -e $lightdm ]]
expect "hybrid removes the overrides"
"${cli[@]}" gpu status --json |
    python3 -c 'import json, sys; d = json.load(sys.stdin); sys.exit(not (d["mode"] == "hybrid" and d["hybrid"]))'
expect "status reports hybrid"

echo "== remove: the packages leave, configure cleans up"
pacman -Rns --noconfirm nvidia-580xx-utils nvidia-580xx-settings linux-big-nvidia-580xx-open \
    nvidia-prime &>"$log"
expect "packages removed"
"${cli[@]}" gpu configure &>"$log"
expect "configure"
[[ ! -e /etc/modules-load.d/big-driver-manager-nvidia.conf && ! -e /etc/big-driver-manager/gpu-mode ]]
expect "driver files and mode cleared"
pacman -Q switcheroo-control >/dev/null
expect "switcheroo kept"

echo "== boot of a fresh hybrid machine"
"${cli[@]}" gpu boot &>"$log" && [[ $(</etc/big-driver-manager/gpu-mode) == hybrid ]]
expect "hybrid recorded"

echo "== installer: --root into a target"
target=/mnt/target
mkdir -p "$target"/{etc,usr/bin,var/lib/pacman}
fake_kernel "$target"
# The installer copies the system first: a target with no package reads as a
# failed query.
pacman -Sy --noconfirm --config /opt/mhwd/pacman-mhwd.conf --root "$target" mesa &>"$log"
expect "target holds a system"
"${cli[@]}" gpu install --root "$target" "${offline[@]}" &>"$log"
expect "install into the target"
pacman -Q --root "$target" nvidia-utils linux-big-nvidia-open &>/dev/null
expect "drivers in the target"
[[ -f $target/etc/modules-load.d/big-driver-manager-nvidia.conf ]]
expect "files in the target"
! pacman -Q linux-big-nvidia-open &>/dev/null
expect "live system untouched"
! grep -q '^\$ modprobe' "$log"
expect "no module loaded for another root"

echo "== a --root someone else prepared"
theirs=$work/theirs
mkdir -p "$theirs"/{etc,usr/bin,usr/lib,var/lib/pacman}
chown -R builder "$theirs"
"${cli[@]}" gpu install --root "$theirs" "${offline[@]}" &>"$log"
(($? == 2)) && grep -q 'not owned by root' "$log"
expect "refused"
[[ -z $(ls -A "$theirs/var/lib/pacman") ]]
expect "nothing installed there"

echo "== kernels"
printf '[mhwd]\nSigLevel = Never\nServer = file://%s\n' "$repository" >>/etc/pacman.conf
pacman -Sy &>"$log"
"${cli[@]}" kernel list --json |
    python3 -c 'import json, sys; sys.exit(not any(k["name"] == "linux612" and not k["installed"] for k in json.load(sys.stdin)["kernels"]))'
expect "the repositories' kernels are offered"
[[ $("${cli[@]}" -l) == *linux612* ]]
expect "mhwd-kernel -l is understood"
"${cli[@]}" kernel install linux-does-not-exist --yes &>"$log"
(($? == 1))
expect "unknown kernel refused"
[[ $("${cli[@]}" kernel list) != *$'\033'* ]]
expect "no color without a terminal"

if ((failed)); then
    echo "SOME FAILED"
    exit 1
fi
echo "ALL PASSED"
