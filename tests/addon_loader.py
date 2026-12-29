"""Loads add-on modules straight from addon/, so the tests run without Anki, and the stand-ins they run with.

Each test file names its modules itself, so two files never share a copy one of them patched."""

import importlib.util
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

ADDON = Path(__file__).resolve().parents[1] / "addon"


# The packager writes the rules bindings here; native_rules loads them by path, not as modules.
GENERATED = ADDON / "rules"


def addon_files():
    """The add-on's own Python files, without the generated rules bindings."""
    return sorted(path for path in ADDON.rglob("*.py") if GENERATED not in path.parents)


def load_module(name, file, package=False):
    """addon/`file` as module `name`. As a package (for __init__.py), its relative imports load from addon/,
    and its saved token goes to a file of its own in a temporary folder, not to addon/user_files."""
    if package:
        credential = load_module(name + ".credential", "credential.py")
        folder = tempfile.TemporaryDirectory()
        credential.PATH = Path(folder.name) / "credential.json"
        credential.folder = folder
    spec = importlib.util.spec_from_file_location(
        name, ADDON / file, submodule_search_locations=[str(ADDON)] if package else None
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_in_package(package, name):
    """addon/`name`.py inside a stand-in package, so its relative imports work without running
    __init__.py. A module loads once per package."""
    if package not in sys.modules:
        stand_in = ModuleType(package)
        stand_in.__path__ = [str(ADDON)]
        sys.modules[package] = stand_in
    full = package + "." + name
    return sys.modules.get(full) or load_module(full, name + ".py")


class _Hooks(SimpleNamespace):
    """aqt.gui_hooks where every hook is a list, made the first time the add-on names it."""

    def __getattr__(self, name):
        hook = []
        setattr(self, name, hook)
        return hook


class AddonMeta:
    """aqt.addons.AddonMeta stand-in: reads the point-version window from the manifest."""

    def __init__(self, min_point, max_point):
        self.min_point = min_point
        self.max_point = max_point

    @classmethod
    def from_json_meta(cls, package, manifest):
        return cls(manifest.get("min_point_version", 0), manifest.get("max_point_version", 0))

    def compatible(self):
        return self.min_point <= ANKI_VERSION and (not self.max_point or self.max_point >= ANKI_VERSION)


class InstallError(Exception):
    """aqt.addons.InstallError stand-in, carrying the message an install failure reports."""

    def __init__(self, err):
        super().__init__(err)
        self.errmsg = err


# The Anki version anki.utils.int_version() reports under fake_anki: the add-on's minimum.
ANKI_VERSION = 231000


def fake_anki(test, mw):
    """Replaces aqt, aqt.utils, aqt.addons, aqt.qt, anki, anki.lang and anki.utils with stand-ins
    until `test` ends.

    aqt.mw is `mw`, Qt names are mocks, the language is English and Anki is ANKI_VERSION.
    Returns the aqt stand-in."""
    aqt = ModuleType("aqt")
    aqt.mw, aqt.gui_hooks = mw, _Hooks()
    utils = ModuleType("aqt.utils")
    utils.tooltip, utils.openLink, utils.showInfo, utils.show_info = Mock(), Mock(), Mock(), Mock()
    addons = ModuleType("aqt.addons")
    addons.AddonMeta, addons.InstallError = AddonMeta, InstallError
    qt = ModuleType("aqt.qt")
    qt.__getattr__ = lambda name: Mock()
    anki = ModuleType("anki")
    anki.lang = ModuleType("anki.lang")
    anki.lang.current_lang = "en"
    anki.utils = ModuleType("anki.utils")
    anki.utils.int_version = lambda: ANKI_VERSION

    modules = patch.dict(sys.modules, {
        "aqt": aqt, "aqt.utils": utils, "aqt.addons": addons, "aqt.qt": qt, "anki": anki,
        "anki.lang": anki.lang, "anki.utils": anki.utils,
    })
    modules.start()
    test.addCleanup(modules.stop)
    return aqt


class FakeApi:
    """A signed-in client.Client whose _request answers by path from `answers`; an exception answer is raised.

    `sent` lists each request as (path, body, method)."""

    user = "hill"
    base = "https://quest.example"
    token = "token"

    def __init__(self, answers=None):
        self.answers, self.sent = dict(answers or {}), []

    def _request(self, path, body=None, method=None):
        self.sent.append((path, body, method))
        answer = self.answers[path]
        if isinstance(answer, Exception):
            raise answer
        return answer
