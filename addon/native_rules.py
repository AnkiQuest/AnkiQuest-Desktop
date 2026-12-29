"""The shared rules for Python: AnkiQuest-Server's crates/rules as a UniFFI library and its
Python bindings, for rules the add-on needs synchronously, outside a page (day verdicts).

The packager writes the library of each desktop platform, with a copy of the bindings, to
rules/<platform>/ from the newest rules-<N> release, recorded in rules/release.json. The
bindings load the library next to them with ctypes, so one library serves every Python version:

    rules/<platform>/ankiquest_rules.py ──ctypes──▶ rules/<platform>/libankiquest_rules.so
          ▲ load()
    day_verdict.verdict

On Windows both load from a copy in the temporary folder (_unlocked).

What pages draw uses the WebAssembly module instead (rules.py).
"""

import hashlib
import importlib.util
import os
import platform
import sys
import tempfile
from pathlib import Path

# Where the packager writes each platform's folder.
FOLDER = Path(__file__).resolve().parent / "rules"

# The bindings' file in each folder.
BINDINGS = "ankiquest_rules.py"

# platform.machine()'s names for the CPUs the release builds for.
_CPUS = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "arm64"}

# The platform folder for (operating system, CPU).
_PLATFORMS = {
    ("linux", "x86_64"): "linux-x86_64",
    ("linux", "aarch64"): "linux-aarch64",
    ("windows", "x86_64"): "windows-x86_64",
    ("macos", "arm64"): "macos-arm64",
    ("macos", "aarch64"): "macos-arm64",
    ("macos", "x86_64"): "macos-x86_64",
}

_cache = {}


def _system(name):
    """sys.platform as the folder names it: linux, windows or macos."""
    if name.startswith("linux"):
        return "linux"
    if name in ("win32", "cygwin"):
        return "windows"
    if name == "darwin":
        return "macos"
    return name


def platform_folder(system=None, machine=None):
    """The folder name of this platform's library, or None where the add-on ships none."""
    system = _system(sys.platform if system is None else system)
    cpu = _CPUS.get((platform.machine() if machine is None else machine).lower())
    return _PLATFORMS.get((system, cpu))


def _unlocked(folder, system, temp):
    """The folder to load `folder`'s library from. Windows locks a loaded library's file, and Anki
    updates an add-on by deleting its folder, so there it is a copy under `temp` (the user's own
    on Windows), named by its contents and shared by later starts. Its files are compared with
    the add-on's at every load."""
    if system != "windows":
        return folder
    files = {path.name: path.read_bytes() for path in sorted(folder.iterdir()) if path.is_file()}
    digest = hashlib.sha256()
    for name, data in files.items():
        digest.update(name.encode() + hashlib.sha256(data).digest())
    copy = temp / ("ankiquest-rules-" + digest.hexdigest()[:16])
    copy.mkdir(parents=True, exist_ok=True)

    # An equal file stays: another Anki may have it loaded.
    for name, data in files.items():
        target = copy / name
        if target.is_file() and target.read_bytes() == data:
            continue
        partial = copy / ("%s.%d.part" % (name, os.getpid()))
        partial.write_bytes(data)
        os.replace(partial, target)
    return copy


def load():
    """The bindings module for this platform, loaded once; None where there is no library or it
    cannot be loaded, which leaves the rules it serves unknown."""
    if "module" in _cache:
        return _cache["module"]
    _cache["module"] = None
    folder = platform_folder()
    if folder is None:
        print("ankiquest rules: no library for", sys.platform, platform.machine())
        return None
    try:
        path = _unlocked(FOLDER / folder, _system(sys.platform), Path(tempfile.gettempdir())) / BINDINGS
        spec = importlib.util.spec_from_file_location(__name__ + "_bindings", path)
        module = importlib.util.module_from_spec(spec)
        # On Windows UniFFI formats the whole DLL path, including the temp
        # directory. Escape braces only while it builds the library name.
        if _system(sys.platform) == "windows":
            module.__file__ = str(path).replace("{", "{{").replace("}", "}}")
        spec.loader.exec_module(module)
        module.__file__ = str(path)
    except Exception as error:
        print("ankiquest rules:", error)
        return None
    _cache["module"] = module
    return module
