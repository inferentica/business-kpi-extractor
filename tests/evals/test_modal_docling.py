"""The Modal benchmark ships an explicit allowlist: the worker's complete import closure, nothing else of the repository, with no
workspace identity, volume or secret in the entry point. Read without importing `modal`."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "kpi_extractor" / "evals" / "modal_docling.py"


def constants() -> dict:
    out = {}
    for node in ast.parse(SOURCE.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and isinstance(node.value, (ast.Tuple, ast.Constant)):
            out[node.targets[0].id] = ast.literal_eval(node.value)
    return out


def repo_imports(path: Path) -> set[str]:
    """The in-repository files a module imports (relative and absolute), as repository-relative paths."""
    package = list(path.relative_to(ROOT).with_suffix("").parts[:-1])
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            base = package[:len(package) - (node.level - 1)] if node.level else []
            module = [*base, *(node.module.split(".") if node.module else [])]
            if module[:1] != ["kpi_extractor"]:
                continue
            candidates = [module] + [[*module, alias.name] for alias in node.names]
        elif isinstance(node, ast.Import):
            candidates = [a.name.split(".") for a in node.names if a.name.startswith("kpi_extractor")]
        else:
            continue
        for parts in candidates:
            for target in (ROOT.joinpath(*parts).with_suffix(".py"), ROOT.joinpath(*parts, "__init__.py")):
                if target.exists():
                    found.add(target.relative_to(ROOT).as_posix())
    return found


def test_the_allowlist_is_the_workers_import_closure():
    shipped = set(constants()["SHIPPED_FILES"])
    closure, todo = set(), ["kpi_extractor/readers/docling/worker.py", "kpi_extractor/readers/docling/__init__.py"]
    while todo:
        name = todo.pop()
        if name in closure:
            continue
        closure.add(name)
        todo += sorted(repo_imports(ROOT / name))
        for parent in Path(name).parents:                  # importing a module imports its packages' __init__
            init = (parent / "__init__.py").as_posix()
            if (ROOT / init).exists():
                todo.append(init)
    assert closure == shipped, f"ship exactly the closure: extra {sorted(shipped - closure)}, missing {sorted(closure - shipped)}"
    assert all((ROOT / name).is_file() for name in shipped)


def test_the_entry_point_pins_and_names_no_workspace_volume_or_secret():
    tree = ast.parse(SOURCE.read_text())
    tree.body = tree.body[1:]                      # the docstring says what is not used
    text = ast.unparse(tree)
    c = constants()
    assert c["DOCLING"] == "docling==2.155.0" and c["RAPIDOCR"] == "rapidocr==3.10.0" and c["PYTHON"] == "3.12"
    assert c["FUNCTION_TIMEOUT"] <= 1800 and c["WORKER_TIMEOUT"] < c["FUNCTION_TIMEOUT"]
    assert (ROOT / c["LOCK"]).is_file() and "docling==2.155.0" in (ROOT / c["LOCK"]).read_text()
    for forbidden in ("Volume", "Secret", "NetworkFileSystem", "CloudBucketMount", ".deploy(", "environment_name", "ac-", "workspace"):
        assert forbidden not in text, forbidden
    assert "MODAL_ENVIRONMENT" in text and "max_containers=1" in text and "retries=0" in text
