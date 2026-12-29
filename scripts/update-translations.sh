#!/bin/bash
# Refreshes each package's template from the texts in its sources and merges it
# into the package's catalogs. Run it after changing a text.
#
# The packages compile the catalogs, and translate the desktop entry, the
# metainfo and the polkit policy with them, when they are built
# (pkgbuild/PKGBUILD). Needs gettext, appstream and polkit: the last two ship the
# rules that tell xgettext what to read in their files.
set -euo pipefail
export LC_ALL=C.UTF-8

extract() {
    xgettext --from-code=UTF-8 --add-location=file --sort-by-file \
        --keyword=N_ --keyword=pgettext:1c,2 --add-comments=Translators \
        --package-name="$domain" --copyright-holder="BigLinux Team" \
        --msgid-bugs-address="https://github.com/biglinux/biglinux-driver-manager/issues" \
        --output="locale/$domain.pot" "$@"
}

merge() {
    local catalog
    for catalog in locale/*.po; do
        msgmerge --quiet --update --backup=none --no-fuzzy-matching --add-location=file \
            "$catalog" "locale/$domain.pot"
        msgattrib --no-obsolete --output-file="$catalog" "$catalog"
    done
}

cd "$(dirname "$0")/../big-driver-manager-cli"
domain=big-driver-manager-cli
extract --language=Python usr/bin/big-driver-manager-cli \
    usr/share/big-driver-manager-cli/core/*.py locale/extra_msgids.py
extract --join-existing --language=Shell usr/share/big-driver-manager-cli/video-notice
extract --join-existing usr/share/polkit-1/actions/br.com.biglinux.drivermanager.cli.policy
merge

cd ../biglinux-driver-manager
domain=biglinux-driver-manager
extract --language=Python usr/share/big-driver-manager/{,ui/}*.py
extract --join-existing usr/share/applications/br.com.biglinux.drivermanager.desktop \
    usr/share/metainfo/br.com.biglinux.drivermanager.metainfo.xml
merge
