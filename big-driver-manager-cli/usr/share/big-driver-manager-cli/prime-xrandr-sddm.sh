#!/bin/sh
# SDDM DisplayCommand for gpu mode nvidia: the PRIME setup, then the
# DisplayCommand configured before ours (SDDM takes only one), or SDDM's own
# Xsetup. SDDM reads these files in this order, the last setting winning.
root=${BDM_SDDM_ROOT:-}
"${BDM_PRIME_SCRIPT:-/usr/share/big-driver-manager-cli/prime-xrandr.sh}"
previous=$(sed -n '/big-driver-manager-cli/d
    s/^[[:space:]]*DisplayCommand[[:space:]]*=[[:space:]]*//p' \
    "$root"/usr/lib/sddm/sddm.conf.d/* "$root"/etc/sddm.conf.d/* \
    "$root/etc/sddm.conf" 2>/dev/null | tail -n 1)
previous=${previous:-/usr/share/sddm/scripts/Xsetup}
if [ -x "${previous%% *}" ]; then
    exec $previous
fi
exit 0
