"""Keeps the code modular: each module may only import the modules listed here.

The spec's module table (PRODUCT_FEATURES.md section 4) says, e.g., `rules` has no I/O
and `tms_client` makes no business decisions. This test turns that into a rule
that fails the build if someone adds an import across a boundary.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

# module (or package prefix) -> app modules it is allowed to import
ALLOWED: dict[str, set[str]] = {
    "app.clock": set(),
    "app.config": set(),
    "app.db": set(),
    "app.models": set(),
    "app.rules": {"app.clock", "app.rules"},  # pure functions, no DB, no HTTP
    "app.templates": set(),  # text only
    "app.tms": set(),  # package marker only
    "app.tms.client": set(),  # HTTP + outcome mapping only
    "app.limiter": set(),
    "app.tms.fake": {"app.clock"},
    "app.tms.queue": {"app.clock", "app.models", "app.tms.client", "app.limiter"},
    # agent: talks to Sarvam only. No TMS, no database (tools return effects instead).
    "app.agent": set(),
    "app.agent.sarvam": {"app.limiter"},
    "app.agent.tools": {"app.rules"},
    "app.agent.prompt": {"app.agent.tools", "app.rules"},
    "app.agent.harness": {"app.agent", "app.rules", "app.templates"},
    "app.agent.factory": {"app.agent", "app.config", "app.limiter"},
    # engine core: turn logic in memory. No HTTP, no database, no TMS (T10 adds those around it).
    "app.engine": set(),
    "app.engine.core": {"app.agent.harness", "app.agent.prompt", "app.agent.tools", "app.clock", "app.rules",
                        "app.templates"},
    "app.main": {"app.config", "app.db"},
}


def _module_name(path: Path) -> str:
    rel = path.relative_to(APP.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _app_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name.startswith("app")}
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app"):
            found.add(node.module)
    return found


def _rule_for(module: str) -> tuple[str, set[str]] | None:
    matches = [k for k in ALLOWED if module == k or module.startswith(k + ".")]
    if not matches:
        return None
    key = max(matches, key=len)
    return key, ALLOWED[key]


def _allowed(imported: str, allowed: set[str]) -> bool:
    return any(imported == a or imported.startswith(a + ".") for a in allowed)


def test_every_module_has_a_boundary_rule():
    missing = [
        _module_name(p) for p in APP.rglob("*.py")
        if _module_name(p) != "app" and _rule_for(_module_name(p)) is None
    ]
    assert missing == [], f"add these modules to ALLOWED: {missing}"


def test_no_module_imports_across_its_boundary():
    violations = []
    for path in APP.rglob("*.py"):
        module = _module_name(path)
        rule = _rule_for(module)
        if rule is None:
            continue
        _, allowed = rule
        for imported in _app_imports(path):
            if imported == "app" or _allowed(imported, allowed):
                continue
            violations.append(f"{module} imports {imported}")
    assert violations == []
