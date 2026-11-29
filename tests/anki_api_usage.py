"""The host APIs used by the add-on, shared by the real-Anki and source compatibility checks."""
import ast
from pathlib import Path
import re


def addon_trees():
    for file in sorted((Path(__file__).resolve().parents[1] / "addon").rglob("*.py")):
        yield ast.parse(file.read_text("utf-8"), filename=str(file), feature_version=(3, 9))


def members(trees):
    paths, hooks = set(), set()
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"\w+_(did|will)_\w+", node.value):
                hooks.add(node.value)
            if not isinstance(node, ast.Attribute):
                continue
            parts, at = [], node
            while isinstance(at, ast.Attribute):
                parts.append(at.attr)
                at = at.value
            if isinstance(at, ast.Name):
                parts.append(at.id)
            parts.reverse()
            if "mw" in parts:
                paths.add(tuple(parts[parts.index("mw") + 1:]))
            if len(parts) > 1 and parts[0] == "gui_hooks":
                hooks.add(parts[1])
    return paths, hooks
