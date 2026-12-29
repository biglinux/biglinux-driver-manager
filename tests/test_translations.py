"""The catalogs of both packages, and what the packages do with them."""

import gettext
import io
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOMAINS = ("big-driver-manager-cli", "biglinux-driver-manager")


@pytest.mark.parametrize("domain", DOMAINS)
def test_catalogs_are_complete_and_valid(domain):
    template = ROOT / domain / "locale" / f"{domain}.pot"
    refused = []
    for catalog in sorted(template.parent.glob("*.po")):
        for command in (
            ["msgcmp", catalog, template],
            ["msgfmt", "--check", "--output-file=/dev/null", catalog],
        ):
            result = subprocess.run(
                command, capture_output=True, text=True, check=False
            )
            if result.returncode:
                refused.append(result.stderr)
    assert refused == []


def test_both_packages_have_the_same_languages():
    cli, interface = (
        {catalog.stem for catalog in (ROOT / domain / "locale").glob("*.po")}
        for domain in DOMAINS
    )
    assert cli == interface


# Oracle: Russian, Ukrainian and Slovak grammar. Ukrainian and Slovak number
# their forms unusually, so a msgstr[i] is easily written in the wrong place.
@pytest.mark.parametrize(
    ("language", "forms"),
    [
        ("ru", ("1 драйвер", "2 драйвера", "5 драйверов", "21 драйвер")),
        ("uk", ("1 драйвер", "2 драйвери", "5 драйверів", "21 драйвер")),
        ("sk", ("1 ovládač", "2 ovládače", "5 ovládačov", "21 ovládačov")),
    ],
)
def test_counts_take_the_language_form(language, forms):
    catalog = ROOT / "biglinux-driver-manager/locale" / f"{language}.po"
    compiled = subprocess.run(
        ["msgfmt", "--output-file=-", catalog], capture_output=True, check=True
    ).stdout
    ngettext = gettext.GNUTranslations(io.BytesIO(compiled)).ngettext
    counted = tuple(
        ngettext("{} driver", "{} drivers", n).format(n) for n in (1, 2, 5, 21)
    )
    assert counted == forms


@pytest.mark.parametrize(
    ("package", "translated"),
    [
        (
            "big-driver-manager-cli",
            {
                "polkit-1/actions/br.com.biglinux.drivermanager.cli.policy": (
                    '<message xml:lang="zh_TW">'
                ),
            },
        ),
        (
            "biglinux-driver-manager",
            {
                "applications/br.com.biglinux.drivermanager.desktop": "Name[pt_BR]=",
                "metainfo/br.com.biglinux.drivermanager.metainfo.xml": (
                    '<name xml:lang="de">'
                ),
            },
        ),
    ],
)
def test_package_carries_translations(tmp_path, package, translated):
    """Without a list of languages msgfmt translates nothing and succeeds."""
    shutil.copytree(
        ROOT / package,
        tmp_path / "biglinux-driver-manager" / package,
        symlinks=True,
        ignore=shutil.ignore_patterns("assets", "tests", "__pycache__", "*.mo"),
    )
    pkgdir = tmp_path / "pkg"
    pkgdir.mkdir()
    subprocess.run(
        ["bash", "-ec", 'source "$0"; pkgname=$1; "package_$1"']
        + [ROOT / "pkgbuild/PKGBUILD", package],
        env={"PATH": "/usr/bin", "srcdir": str(tmp_path), "pkgdir": str(pkgdir)},
        check=True,
    )
    share = pkgdir / "usr/share"
    for file, line in translated.items():
        assert line in (share / file).read_text(encoding="utf-8")
    assert (share / f"locale/pt_BR/LC_MESSAGES/{package}.mo").is_file()
