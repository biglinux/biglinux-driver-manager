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


def test_templates_hold_the_texts_of_the_sources(tmp_path):
    for directory in (*DOMAINS, "scripts"):
        shutil.copytree(
            ROOT / directory,
            tmp_path / directory,
            symlinks=True,
            ignore=shutil.ignore_patterns("tests", "__pycache__", "*.po"),
        )
    # Without catalogs to merge into, the loop over them has nothing to do.
    script = tmp_path / "scripts/update-translations.sh"
    subprocess.run(["bash", "-O", "nullglob", script], check=True)
    for domain in DOMAINS:
        template = Path(domain, "locale", f"{domain}.pot")
        kept, extracted = ROOT / template, tmp_path / template
        for definitions, references in ((kept, extracted), (extracted, kept)):
            subprocess.run(
                ["msgcmp", "--use-untranslated", definitions, references], check=True
            )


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
    ("package", "generated"),
    [
        (
            "big-driver-manager-cli",
            {
                "share/polkit-1/actions/br.com.biglinux.drivermanager.cli.policy": (
                    '<message xml:lang="zh_TW">'
                ),
            },
        ),
        (
            "biglinux-driver-manager",
            {
                "share/applications/br.com.biglinux.drivermanager.desktop": (
                    "Name[pt_BR]="
                ),
                "share/metainfo/br.com.biglinux.drivermanager.metainfo.xml": (
                    '<name xml:lang="de">'
                ),
                "lib/udev/hwdb.d/70-big-driver-manager.hwdb": ("usb:v0BDApC811*\n"),
            },
        ),
    ],
)
def test_package_holds_generated_files(tmp_path, package, generated):
    """Without a list of languages msgfmt translates nothing and succeeds."""
    source = tmp_path / "biglinux-driver-manager"
    for directory in DOMAINS:
        shutil.copytree(
            ROOT / directory,
            source / directory,
            symlinks=True,
            ignore=shutil.ignore_patterns("tests", "__pycache__", "*.mo"),
        )
    # As the test suite leaves it: an upgrade fails on shipped bytecode.
    (source / package / "usr/share/__pycache__").mkdir()
    pkgdir = tmp_path / "pkg"
    pkgdir.mkdir()
    subprocess.run(
        ["bash", "-ec", 'source "$0"; pkgname=$1; "package_$1"']
        + [ROOT / "pkgbuild/PKGBUILD", package],
        env={"PATH": "/usr/bin", "srcdir": str(tmp_path), "pkgdir": str(pkgdir)},
        check=True,
    )
    for file, line in generated.items():
        assert line in (pkgdir / "usr" / file).read_text(encoding="utf-8")
    catalog = pkgdir / f"usr/share/locale/pt_BR/LC_MESSAGES/{package}.mo"
    assert catalog.is_file()
    assert not list(pkgdir.rglob("__pycache__"))
