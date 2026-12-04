"""Reader boundaries (Phase 2, P2-12): the readers, the XBRL package and the document parsers read documents and return
evidence; they never reach storage, the control plane, pipeline stages, the owner path or compute and network code, and a
reader never builds on another reader. Existing exceptions are named below with the reason; a new one fails the test."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "kpi_extractor"
LAYERS = ("readers", "xbrl", "documents")

# Packages and modules a reader-layer module never imports.
FORBIDDEN_INTERNAL = ("kpi_extractor.ops", "kpi_extractor.store", "kpi_extractor.pipeline", "kpi_extractor.steps",
                      "kpi_extractor.owner", "kpi_extractor.evals", "kpi_extractor.compute")
FORBIDDEN_EXTERNAL = ("httpx", "requests", "urllib.request", "http.client", "socket", "modal", "boto3", "botocore", "openai",
                      "anthropic", "aiohttp", "supabase", "redis")
# `kpi_extractor.ai` holds task prompts and answer schemas, with no network client (the clients are in ops/control.py); the
# readers that take an AI pointer (a quote, a table cell) import its Locator types. The new evidence modules import none.
AI_SCHEMAS = "kpi_extractor.ai"
AI_IMPORTERS = {"readers/anchor.py", "readers/extract.py", "readers/quoted_rows.py", "readers/replay.py", "readers/row_finder.py"}
# Readers that import another reader today. Each is shared logic that has not moved down into a lower layer yet; a new
# reader-to-reader import is a failure.
READER_TO_READER = {
    "readers/prospectus.py": {"release_breakdowns"},        # line_key, the one way breakdown line names are keyed
    "readers/release_columns.py": {"release_breakdowns"},   # line_key
    "readers/release_statements.py": {"statements"},        # _label
    "readers/row_finder.py": {"extract"},                   # _row_label
    "readers/replay.py": {"anchor", "extract", "period_column", "quoted_rows", "row_finder"},  # replay re-runs the readers' rules on a new filing
}
# The evidence modules (contract v2) are new and stay clean: no AI import, no other reader.
EVIDENCE_MODULES = ("readers/table_evidence.py", "readers/text_evidence.py", "xbrl/evidence.py", "sources/documents.py")


def imports_of(path: Path) -> set[str]:
    """Every module a file imports, as dotted names (relative imports resolved), with each imported name appended too."""
    package = list(path.relative_to(ROOT).with_suffix("").parts[:-1])
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            base = package[:len(package) - (node.level - 1)] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])]) if node.level else (node.module or "")
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def under(name: str, prefixes) -> bool:
    return any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes)


def layer_files():
    for layer in LAYERS:
        yield from sorted((PACKAGE / layer).rglob("*.py"))


def rel(path: Path) -> str:
    return path.relative_to(PACKAGE).as_posix()


def test_the_reader_layers_import_no_storage_control_plane_pipeline_owner_or_compute_code():
    found = [f"{rel(path)} imports {name}" for path in layer_files() for name in sorted(imports_of(path))
             if under(name, FORBIDDEN_INTERNAL) or under(name, FORBIDDEN_EXTERNAL)]
    assert not found, "; ".join(found)


def test_only_the_named_readers_import_the_ai_schemas():
    found = [rel(path) for path in layer_files() if any(under(name, (AI_SCHEMAS,)) for name in imports_of(path))
             and rel(path) not in AI_IMPORTERS]
    assert not found, f"these import kpi_extractor.ai: {found}"


def test_a_reader_imports_another_reader_only_where_it_is_named():
    problems = []
    for path in sorted((PACKAGE / "readers").glob("*.py")):
        others = {name.split(".")[2] for name in imports_of(path)
                  if name.startswith("kpi_extractor.readers.") and name.split(".")[2] != path.stem}
        extra = others - READER_TO_READER.get(rel(path), set())
        if extra:
            problems.append(f"{rel(path)} imports reader {sorted(extra)}")
    assert not problems, "; ".join(problems)


def test_the_named_exceptions_still_exist():
    """An exception that is no longer needed is removed from the lists above."""
    for name, wanted in READER_TO_READER.items():
        others = {n.split(".")[2] for n in imports_of(PACKAGE / name) if n.startswith("kpi_extractor.readers.")}
        assert wanted <= others, f"{name} no longer imports {sorted(wanted - others)}: drop it from READER_TO_READER"
    for name in AI_IMPORTERS:
        assert any(under(n, (AI_SCHEMAS,)) for n in imports_of(PACKAGE / name)), f"{name} no longer imports ai: drop it"


def test_the_evidence_modules_import_only_lower_layers():
    lower = ("kpi_extractor.documents", "kpi_extractor.rules", "kpi_extractor.domain", "kpi_extractor.evidence",
             "kpi_extractor.sources.documents", "kpi_extractor.xbrl.evidence")
    for name in EVIDENCE_MODULES:
        internal = [n for n in imports_of(PACKAGE / name) if n.startswith("kpi_extractor") and n != "kpi_extractor"]
        assert all(under(n, lower) or n == "kpi_extractor.xbrl" for n in internal), \
            f"{name} imports above its layer: {sorted(n for n in internal if not under(n, lower))}"
        assert not any(under(n, (AI_SCHEMAS, "kpi_extractor.sources.sec", "kpi_extractor.sources.archive")) for n in internal), name


def test_source_documents_has_no_network_code():
    imported = imports_of(PACKAGE / "sources/documents.py")
    assert not [n for n in imported if under(n, FORBIDDEN_EXTERNAL) or n.startswith(("kpi_extractor.sources.sec", "kpi_extractor.sources.archive", "edgar"))]
