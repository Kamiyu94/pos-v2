"""Optional independent syntax-tree check. Not the Windows PowerShell 5.1 engine."""

from importlib.metadata import version
from pathlib import Path

import tree_sitter_powershell
from tree_sitter import Language, Parser

script = Path(__file__).resolve().parents[1] / "windows" / "Desktop.ps1"
source = script.read_text("utf-8-sig")
tree = Parser(Language(tree_sitter_powershell.language())).parse(source.encode("utf-8"))
assert not tree.root_node.has_error, tree.root_node
print("PASS Desktop.ps1: complete syntax tree, no error nodes")
for pkg in ("tree-sitter", "tree-sitter-powershell"):
    print(pkg, version(pkg))
print("Static check only. Windows PowerShell 5.1 execution pending.")
