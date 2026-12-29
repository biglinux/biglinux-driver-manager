"""The interface's tests run on a fake GTK: it must be in place before any test
module imports a page."""

from gi_fakes import install_fake_gi

install_fake_gi()
