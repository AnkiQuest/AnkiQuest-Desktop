"""Import the complete shipped add-on with only the Anki and Qt host replaced."""
from importlib import import_module
from unittest import TestCase
from unittest.mock import Mock

from addon_loader import ADDON, addon_files, fake_anki, load_module


class ShippedModules(TestCase):
    def test_imports_on_supported_python(self):
        fake_anki(self, Mock())
        package = load_module("ankiquest_import_test", "__init__.py", package=True)
        for path in addon_files():
            parts = path.relative_to(ADDON).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            with self.subTest(path=path):
                name = ".".join((package.__name__, *parts))
                module = import_module(name)
                self.assertEqual(module.__file__, str(path))
