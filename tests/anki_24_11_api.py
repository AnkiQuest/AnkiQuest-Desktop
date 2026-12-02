"""Check the add-on against Anki 24.11's Python source and Qt declarations as ZIP data."""
import ast
from collections import defaultdict
from contextlib import ExitStack
from functools import cache
import hashlib
from io import BytesIO
import os
from pathlib import Path
import symtable
import unittest
from urllib.request import urlopen
from zipfile import ZipFile

from anki_api_usage import addon_trees, members


# Classes behind the main-window services exercised by the real-Anki smoke.
SERVICES = {
    (): ("aqt.main.AnkiQt",),
    ("addonManager",): ("aqt.addons.AddonManager",),
    ("col",): ("anki.collection.Collection",),
    ("col", "db"): ("anki.dbproxy.DBProxy",),
    ("col", "decks"): ("anki.decks.DeckManager",),
    ("col", "sched"): ("anki.scheduler.v3.Scheduler", "anki.scheduler.base.SchedulerBase"),
    ("deckBrowser",): ("aqt.deckbrowser.DeckBrowser",),
    ("form",): ("_aqt.forms.main_qt6.Ui_MainWindow",),
    ("pm",): ("aqt.profiles.ProfileManager",),
    ("progress",): ("aqt.progress.ProgressManager",),
    ("taskman",): ("aqt.taskman.TaskManager",),
}
HOST_PACKAGES = {"anki", "aqt", "PyQt6"}


class ReleaseSources:
    def __init__(self, stack):
        self.files = {}
        folder = os.environ.get("ANKIQUEST_24_11_WHEELS")
        pins = Path(__file__).with_name("anki-24.11-sources.sha256")
        for line in pins.read_text(encoding="ascii").splitlines():
            digest, url = line.split()
            filename = url.rsplit("/", 1)[1]
            if folder:
                data = (Path(folder) / filename).read_bytes()
            else:
                with urlopen(url, timeout=45) as response:
                    data = response.read()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"Unexpected SHA-256 for {filename}")
            wheel = stack.enter_context(ZipFile(BytesIO(data)))
            for name in wheel.namelist():
                if name.endswith((".py", ".pyi")):
                    self.files[name] = wheel

    def location(self, module):
        path = module.replace(".", "/")
        for suffix in (".pyi", ".py", "/__init__.pyi", "/__init__.py"):
            if path + suffix in self.files:
                return path + suffix
        return None

    @cache
    def source(self, module):
        path = self.location(module)
        if path is None:
            raise AssertionError(f"Missing 24.11 module {module}")
        return self.files[path].read(path).decode("utf-8")

    @cache
    def exports(self, module):
        # aqt.qt selects a Qt version at runtime. The add-on requires Qt 6.
        if module == "aqt.qt":
            return self.exports("aqt.qt.qt6")
        code = self.source(module)
        table = symtable.symtable(code, module, "exec")
        names = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported()}
        if module in ("aqt.qt.qt6", "aqt.gui_hooks"):
            for node in ast.parse(code).body:
                if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                    names.update(self.exports(node.module))
        return names

    @cache
    def host_class(self, qualified):
        module, name = qualified.rsplit(".", 1)
        for node in ast.parse(self.source(module)).body:
            if isinstance(node, ast.ClassDef) and node.name == name:
                return node
        raise AssertionError(f"Missing 24.11 class {qualified}")


class AddonOnAnki2411(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = ReleaseSources(cls.enterClassContext(ExitStack()))
        # Parsing every shipped module with 3.9's grammar also checks the syntax floor.
        cls.trees = list(addon_trees())

    def test_host_imports_and_hooks(self):
        imports = defaultdict(set)
        for tree in self.trees:
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    if node.module.split(".")[0] in HOST_PACKAGES:
                        imports[node.module].update(alias.name for alias in node.names)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in HOST_PACKAGES:
                            self.assertIsNotNone(self.release.location(alias.name), alias.name)
        _, hooks = members(self.trees)
        imports["aqt.gui_hooks"].update(hooks)
        for module, names in imports.items():
            for name in sorted(names - self.release.exports(module)):
                with self.subTest(module=module, name=name):
                    self.assertIsNotNone(self.release.location(f"{module}.{name}"))

    def test_main_window_services(self):
        paths, _ = members(self.trees)
        for prefix, classes in SERVICES.items():
            used = {path[-1] for path in paths if path and path[:-1] == prefix}
            declared = set()
            for name in classes:
                cls = self.release.host_class(name)
                declared.update(n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
                declared.update(n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute)
                                and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name)
                                and n.value.id == "self")
            with self.subTest(service=".".join(("mw", *prefix))):
                self.assertEqual(used - declared, set())

    def test_signatures_used_by_smoke(self):
        # The current-version smoke calls these APIs on real objects.
        for host, method, positional, keywords in (
            ("aqt.progress.ProgressManager", "timer", ("self", "ms", "func"), {"repeat", "parent"}),
            ("anki.collection.Collection", "get_config", ("self", "key", "default"), set()),
            ("anki.collection.Collection", "startTimebox", ("self",), set()),
        ):
            with self.subTest(method=method):
                cls = self.release.host_class(host)
                args = next(n.args for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method)
                args_pos = tuple(a.arg for a in (*args.posonlyargs, *args.args))
                self.assertEqual(args_pos[:len(positional)], positional)
                self.assertLessEqual(keywords, {a.arg for a in (*args.args, *args.kwonlyargs)})
                required = set(args_pos[:len(args_pos) - len(args.defaults)])
                required.update(a.arg for a, default in zip(args.kwonlyargs, args.kw_defaults) if default is None)
                self.assertLessEqual(required, set(positional) | keywords)
