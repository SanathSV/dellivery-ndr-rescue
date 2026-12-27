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
    "app.auth": set(),  # Phase 4: signed tokens and try limits, stdlib only
    "app.live": set(),  # Phase 4: the in-process hub for the live pages, no app imports
    "app.logs": {"app.rules"},  # log masking reuses the masker's phone pattern
    "app.tms.fake": {"app.clock"},
    "app.tms.queue": {"app.clock", "app.models", "app.tms.client", "app.limiter"},
    "app.tms.registry": {"app.logs", "app.models", "app.tms.client"},
    "app.tms.ndrs": {"app.models", "app.rules"},  # rules.reasons: a TMS reason spelling -> the official code
    # pincode checks: the TMS client through the key's limiter, a cache; no business decisions
    "app.tms.pincodes": {"app.clock", "app.limiter", "app.rules", "app.tms.client"},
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
    # engine: the core plus I/O (database, job queue). Never the TMS client or Sarvam directly.
    "app.engine.events": {"app.models"},
    "app.engine.engine": {"app.agent.harness", "app.agent.tools", "app.clock", "app.engine", "app.models",
                          "app.rules", "app.tms.queue"},
    # the no-reply step (Phase 3): a seam with no I/O of its own; a voice version brings its own client
    "app.engine.escalation": set(),
    # the silence timer loop: finds due deadlines, calls the engine back. No messages of its own.
    "app.engine.timers": {"app.clock", "app.models"},
    # intake (Phase 3): reads our own key's feed and paces openers. Calls the engine back; never Sarvam.
    "app.intake": set(),
    "app.intake.feed": {"app.clock", "app.engine.events", "app.limiter", "app.tms.client", "app.tms.ndrs"},
    "app.intake.pacer": {"app.clock", "app.engine.events", "app.models", "app.rules"},
    # desk (Phase 4): metrics are read-only queries; the brand store writes its table and audit events
    "app.desk": set(),
    "app.desk.metrics": {"app.models"},
    "app.desk.brands": {"app.engine.events", "app.models", "app.rules"},
    "app.desk.quiet_hours": {"app.engine.events", "app.models", "app.rules"},
    "app.desk.voice_notes": {"app.engine.events", "app.models"},
    # api: HTTP adapters only. They call the engine; they never decide anything themselves.
    "app.api": set(),
    "app.api.common": {"app.auth", "app.engine.engine", "app.live", "app.models", "app.tms.client", "app.tms.ndrs",
                       "app.tms.pincodes", "app.tms.queue", "app.tms.registry"},
    "app.api.sockets": set(),
    "app.api.chat": {"app.api.common", "app.api.sockets", "app.api", "app.auth", "app.engine.engine",
                     "app.engine.events", "app.live", "app.models", "app.rules", "app.speech"},
    "app.speech": set(),  # voice notes: HTTP to Sarvam only
    "app.api.desk": {"app.api.common", "app.api.sockets", "app.api", "app.auth", "app.desk", "app.engine.engine",
                     "app.engine.events", "app.live", "app.models", "app.rules", "app.templates", "app.tms.client",
                     "app.tms.ndrs"},
    "app.api.eval": {"app.api.common", "app.tms.registry"},
    "app.api.conversations": {"app.api.common", "app.models"},
    "app.api.test_mode": {"app.api.common", "app.clock", "app.engine.engine", "app.models", "app.tms.fake",
                          "app.tms.ndrs", "app.tms.pincodes"},
    "app.main": {"app.agent.factory", "app.agent.harness", "app.api", "app.auth", "app.clock", "app.config", "app.db",
                 "app.desk.brands", "app.desk.quiet_hours", "app.desk.voice_notes", "app.logs", "app.speech", "app.engine.engine", "app.engine.escalation", "app.engine.timers",
                 "app.intake", "app.live", "app.rules", "app.tms.pincodes", "app.tms.queue", "app.tms.registry"},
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
