from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml
try:
    import json5
except Exception:  # pragma: no cover
    json5 = None

from .common import ARTIFACTS, write_json

AGENT_ROOT = Path(__file__).resolve().parents[1]
RULES_ROOT = AGENT_ROOT / "rules"
IGNORED_PARTS = {
    "node_modules", ".git", "dist", "build", "coverage", ".next", "reports",
    "playwright-report", "test-results", ".qa-cache", ".aiqa-history", ".codex-backups",
}
SPEC_SUFFIXES = (".spec.ts", ".test.ts", ".spec.tsx", ".test.tsx", ".spec.js", ".test.js")
FOUNDATION_NAMES = {'package.json','package-lock.json','npm-shrinkwrap.json','playwright.config.ts','playwright.config.js','playwright.config.mts','playwright.config.mjs','playwright.config.cjs','tsconfig.json','cucumber.json','cucumber.yaml','cucumber.yml','cucumber.js','cucumber.mjs','cucumber.cjs','cucumber.config.js','cucumber.config.mjs','cucumber.config.cjs','cucumber.config.ts','.cucumberrc','.cucumberrc.json','global-setup.ts','global-teardown.ts'}


@dataclass
class LocatorSymbol:
    file: str
    page_class: str
    name: str
    expression: str
    line: int
    tokens: list[str] = field(default_factory=list)


@dataclass
class MethodSymbol:
    file: str
    page_class: str
    name: str
    signature: str
    body_excerpt: str
    line: int
    locator_refs: list[str] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)


def _read(path: Path, limit: int = 240_000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except Exception:
        return ""


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except Exception:
        return str(path).replace("\\", "/")


def _safe_files(root: Path, suffixes: tuple[str, ...] | None = None) -> Iterable[Path]:
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = {p.lower() for p in path.relative_to(root).parts}
        if rel_parts.intersection(IGNORED_PARTS):
            continue
        if suffixes and not any(path.name.lower().endswith(s.lower()) for s in suffixes):
            continue
        yield path


def _tokens(*values: str) -> list[str]:
    ignore = {
        "page", "pages", "test", "tests", "spec", "case", "scenario", "flow", "the", "and", "with",
        "button", "field", "click", "enter", "select", "verify", "validate", "expect", "open", "navigate",
        "get", "set", "async", "await", "this", "that", "from", "into", "using", "should", "then", "when",
        "given", "element", "screen", "application", "generated", "new", "existing",
    }
    parts = re.findall(r"[a-z0-9]+", " ".join(str(v or "") for v in values).lower())
    return [p for p in parts if len(p) > 2 and p not in ignore]


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _user_spec_stem(value: str) -> str:
    raw = Path(str(value or '').strip()).name
    raw = re.sub(r'(?i)\.(?:spec|test)\.(?:ts|tsx|js|jsx)$', '', raw)
    raw = re.sub(r'(?i)\.(?:ts|tsx|js|jsx)$', '', raw)
    raw = re.sub(r'[^A-Za-z0-9._-]+', '-', raw).strip('._-')
    return raw or 'generated-test'


def _pascal_name(value: str) -> str:
    parts = re.findall(r'[A-Za-z0-9]+', str(value or ''))
    return ''.join(x[:1].upper() + x[1:] for x in parts) or 'GeneratedTest'


def _resolve_template_path(value: str, module: str) -> str:
    out = str(value or '').replace('\\', '/')
    if '<module>' in out:
        out = out.replace('<module>', module or '<module>')
    if '{module}' in out:
        out = out.replace('{module}', module or '{module}')
    return out.strip('/')


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_rules() -> dict[str, Any]:
    profiles: dict[str, Any] = {}
    profile_root = RULES_ROOT / "profiles"
    if profile_root.exists():
        for path in sorted(profile_root.glob("*.yaml")):
            profiles[path.stem] = _load_yaml(path)
    return {
        "stable_workflow": _load_yaml(RULES_ROOT / "stable-workflow.yaml"),
        "playwright_core": _load_yaml(RULES_ROOT / "playwright-core.yaml"),
        "profiles": profiles,
        # Backward-compatible convenience key used by v1.1 reports/tests.
        "racpad": profiles.get("racpad", {}),
        "human_change_policy": _load_yaml(RULES_ROOT / "human-change-policy.yaml"),
    }


def _strip_json_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"(^|\s)//.*?$", r"\1", text, flags=re.M)
    return text


def _tsconfig_aliases(root: Path) -> dict[str, list[str]]:
    path = root / "tsconfig.json"
    if not path.exists():
        return {}
    raw = _read(path)
    try:
        data = json5.loads(raw) if json5 is not None else json.loads(_strip_json_comments(raw))
        paths = ((data.get("compilerOptions") or {}).get("paths") or {})
        return {str(k): [str(vv) for vv in (v if isinstance(v, list) else [v])] for k, v in paths.items()}
    except Exception:
        # String-aware fallback: extract only quoted path mappings inside the paths block.
        result: dict[str, list[str]] = {}
        start = raw.find('"paths"')
        if start < 0:
            return result
        brace = raw.find('{', start)
        if brace < 0:
            return result
        depth, in_string, escaped, end = 0, False, False, -1
        for i in range(brace, len(raw)):
            ch = raw[i]
            if in_string:
                if escaped: escaped = False
                elif ch == '\\': escaped = True
                elif ch == '"': in_string = False
                continue
            if ch == '"': in_string = True
            elif ch == '{': depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    end = i; break
        if end < 0:
            return result
        block = raw[brace + 1:end]
        for m in re.finditer(r'"([^"]+)"\s*:\s*\[(.*?)\]', block, flags=re.S):
            result[m.group(1)] = re.findall(r'"([^"]+)"', m.group(2))
        return result


def _package_json(root: Path) -> dict[str, Any]:
    try:
        data = json.loads((root / "package.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _playwright_configs(root: Path) -> list[str]:
    names = ["playwright.config.ts", "playwright.config.js", "playwright.config.mts", "playwright.config.mjs", "playwright.config.cjs"]
    return [name for name in names if (root / name).exists()]



def _glob_root(pattern: str) -> str:
    """Return the stable directory prefix of a Cucumber glob/file pattern."""
    raw = str(pattern or '').replace('\\', '/').strip().lstrip('./')
    if not raw:
        return ''
    parts = []
    for part in raw.split('/'):
        if any(ch in part for ch in '*?{[('):
            break
        parts.append(part)
    if not parts:
        return ''
    # Exact file paths contribute their parent directory.
    last = parts[-1]
    if '.' in last and not last.startswith('.'):
        parts = parts[:-1]
    return '/'.join(parts).strip('/')


def _cucumber_config_contract(root: Path, configs: list[str]) -> dict[str, Any]:
    """Best-effort, read-only extraction of the repository's Cucumber runtime contract.

    JSON configs are parsed structurally. JS/TS/YAML-like configs are intentionally
    handled conservatively with string extraction so AstraHeal preserves rather than
    rewrites unfamiliar framework configuration.
    """
    if not configs:
        return {}
    name = configs[0]
    path = root / name
    raw = _read(path, 220_000)
    model: dict[str, Any] = {}
    try:
        if path.suffix.lower() == '.json' or path.name.lower() in {'.cucumberrc', '.cucumberrc.json'}:
            data = json.loads(raw)
            if isinstance(data, dict):
                model = data.get('default') if isinstance(data.get('default'), dict) else data
    except Exception:
        model = {}

    def arr(key: str) -> list[str]:
        value = model.get(key) if isinstance(model, dict) else None
        if isinstance(value, list):
            return [str(x) for x in value if str(x).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        # Conservative fallback for JS/TS config source.
        m = re.search(rf"\b{re.escape(key)}\s*:\s*\[(.*?)\]", raw, re.S)
        return re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)) if m else []

    paths = arr('paths')
    requires = arr('require')
    imports = arr('import')
    require_modules = arr('requireModule') or arr('require-module')
    loaders = arr('loader')
    support_patterns = requires + imports
    support_roots = sorted({x for x in (_glob_root(v) for v in support_patterns) if x})
    feature_roots = sorted({x for x in (_glob_root(v) for v in paths) if x})
    return {
        'file': name,
        'paths': paths,
        'require': requires,
        'import': imports,
        'require_module': require_modules,
        'loader': loaders,
        'feature_roots_from_config': feature_roots,
        'support_roots_from_config': support_roots,
    }


def _discover_cucumber_support(root: Path, config_contract: dict[str, Any]) -> dict[str, Any]:
    world_files: set[str] = set()
    hook_files: set[str] = set()
    support_files: set[str] = set()
    configured = list(config_contract.get('require') or []) + list(config_contract.get('import') or [])
    for pattern in configured:
        exact = root / str(pattern)
        if exact.exists() and exact.is_file():
            rel = _rel(exact, root)
            support_files.add(rel)
            low = rel.lower()
            if 'world' in low:
                world_files.add(rel)
            if '/hooks/' in '/' + low or 'hook' in Path(rel).name.lower():
                hook_files.add(rel)
    # Learn support conventions even when config uses globs or auto-discovery.
    for path in _safe_files(root, ('.ts', '.tsx', '.js', '.mjs', '.cjs')):
        rel = _rel(path, root)
        low = rel.lower()
        name = path.name.lower()
        if '/world/' in '/' + low or re.search(r'world\.(?:ts|tsx|js|mjs|cjs)$', name) or name.endswith('world.ts'):
            world_files.add(rel); support_files.add(rel)
        if '/hooks/' in '/' + low or name.endswith(('hooks.ts', 'hooks.js', '.hooks.ts', '.hooks.js')):
            hook_files.add(rel); support_files.add(rel)
    def roots(files: set[str]) -> list[str]:
        return sorted({str(Path(x).parent).replace('\\', '/').strip('/') for x in files if str(Path(x).parent) != '.'})
    return {
        'world_files': sorted(world_files),
        'hook_files': sorted(hook_files),
        'support_files': sorted(support_files),
        'world_roots': roots(world_files),
        'hook_roots': roots(hook_files),
        'support_roots': sorted(set(roots(support_files)) | set(config_contract.get('support_roots_from_config') or [])),
    }

def _cucumber_state(root: Path, package: dict[str, Any]) -> dict[str, Any]:
    deps = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
    config_candidates = (
        "cucumber.json", "cucumber.yaml", "cucumber.yml", "cucumber.js", "cucumber.mjs", "cucumber.cjs",
        "cucumber.config.js", "cucumber.config.mjs", "cucumber.config.cjs", "cucumber.config.ts",
        ".cucumberrc", ".cucumberrc.json",
    )
    configs = [name for name in config_candidates if (root / name).exists()]
    features = [_rel(p, root) for p in _safe_files(root) if p.suffix.lower() == ".feature"]
    installed = "@cucumber/cucumber" in deps or "cucumber" in deps
    config_contract = _cucumber_config_contract(root, configs)
    support = _discover_cucumber_support(root, config_contract)
    # Use actual feature locations first; config globs remain useful evidence when the
    # repository is temporarily empty or a feature folder is generated later.
    actual_feature_roots = sorted({str(Path(x).parent).replace('\\', '/').strip('/') for x in features})
    feature_roots = actual_feature_roots or list(config_contract.get('feature_roots_from_config') or [])
    return {
        "runtime_dependency_present": installed,
        "dependency_version": str(deps.get("@cucumber/cucumber") or deps.get("cucumber") or ""),
        "config_files": configs,
        "config_contract": config_contract,
        "feature_file_count": len(features),
        "sample_feature_files": features[:30],
        "feature_roots": feature_roots,
        "step_definition_dirs": _discover_step_definition_dirs(root),
        **support,
        "ready": bool(installed and (configs or features)),
    }

def _module_dirs(root: Path) -> dict[str, list[str]]:
    roots = {
        "specs": root / "src/test/specs",
        "pages": root / "src/main/pages",
        "fixtures": root / "src/test/resources/fixtures",
        "data_loaders": root / "src/test/resources/data-loader",
        "test_data": root / "src/test/resources/testData",
        "test_suites": root / "src/test/resources/testSuites",
    }
    result: dict[str, list[str]] = {}
    for role, base in roots.items():
        result[role] = sorted([p.name for p in base.iterdir() if p.is_dir()]) if base.exists() else []
    return result


def resolve_module(root: Path, module_hint: str = "", feature: str = "") -> dict[str, Any]:
    dirs = _module_dirs(root)
    candidates = dirs.get("specs") or sorted(set(sum(dirs.values(), [])))
    wanted = _key(module_hint or feature)
    exact = next((m for m in candidates if _key(m) == wanted and wanted), "")
    if exact:
        return {"module": exact, "reason": "exact_normalized_module_match", "candidates": candidates}
    tokens = _tokens(module_hint, feature)
    scored: list[tuple[int, str]] = []
    for module in candidates:
        mk = _key(module)
        score = sum(5 for t in tokens if _key(t) and _key(t) in mk)
        if wanted and wanted in mk:
            score += 10
        if score:
            scored.append((score, module))
    scored.sort(key=lambda x: (-x[0], len(x[1]), x[1].lower()))
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return {"module": scored[0][1], "reason": "semantic_module_match", "candidates": candidates, "scores": scored[:10]}
    return {"module": "", "reason": "ambiguous_or_missing_module", "candidates": candidates, "scores": scored[:10]}


def _class_name(text: str, fallback: str) -> str:
    m = re.search(r"export\s+(?:default\s+)?class\s+([A-Za-z_$][\w$]*)", text)
    return m.group(1) if m else fallback


def _method_symbols(path: Path, root: Path, page_class: str, text: str) -> list[MethodSymbol]:
    results: list[MethodSymbol] = []
    # Handles the dominant RACPAD style: async foo(...) { ... }. This intentionally
    # ignores private utility lambdas and focuses on callable page methods.
    pattern = re.compile(r"(?:^|\n)\s*(?:public\s+|protected\s+|private\s+)?async\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?::\s*[^\{\n]+)?\s*\{", re.M)
    for m in pattern.finditer(text):
        start = m.end()
        depth, i = 1, start
        while i < len(text) and depth:
            if text[i] == "{": depth += 1
            elif text[i] == "}": depth -= 1
            i += 1
        body = text[start:i - 1] if depth == 0 else text[start:start + 1800]
        name = m.group(1)
        sig = f"{name}({m.group(2).strip()})"
        loc_refs = sorted(set(re.findall(r"this\.([A-Za-z_$][\w$]*)", body)))[:40]
        line = text[:m.start()].count("\n") + 1
        results.append(MethodSymbol(
            file=_rel(path, root), page_class=page_class, name=name, signature=sig,
            body_excerpt=re.sub(r"\s+", " ", body).strip()[:500], line=line,
            locator_refs=loc_refs, tokens=sorted(set(_tokens(name, body[:1200]))),
        ))
    return results


def _locator_symbols(path: Path, root: Path, page_class: str, text: str) -> list[LocatorSymbol]:
    results: list[LocatorSymbol] = []
    # Captures class fields such as `private readonly saveButton = this.page.getByRole(...)`
    pattern = re.compile(
        r"(?:^|\n)\s*(?:(?:private|protected|public)\s+)?readonly\s+([A-Za-z_$][\w$]*)\s*=\s*(this\.(?:page\.)?(?:locator|getByRole|getByText|getByTestId|getByLabel|getByPlaceholder|buttonByText|buttonByContainsText|linkByText|linkByContainsText|inputByName|labelledControl)[\s\S]{0,700}?);",
        re.M,
    )
    for m in pattern.finditer(text):
        name = m.group(1)
        expr = re.sub(r"\s+", " ", m.group(2)).strip()
        line = text[:m.start()].count("\n") + 1
        results.append(LocatorSymbol(
            file=_rel(path, root), page_class=page_class, name=name, expression=expr[:700], line=line,
            tokens=sorted(set(_tokens(name, expr))),
        ))
    # RACPAD also has const XPATHs outside the class; index those as selector evidence.
    for m in re.finditer(r"(?:^|\n)\s*const\s+([A-Z][A-Z0-9_]*)\s*=\s*([^;\n]+);", text):
        if not re.search(r"xpath|selector|testid|data-|//", m.group(0), flags=re.I):
            continue
        name = m.group(1)
        expr = re.sub(r"\s+", " ", m.group(2)).strip()
        line = text[:m.start()].count("\n") + 1
        results.append(LocatorSymbol(
            file=_rel(path, root), page_class=page_class, name=name, expression=expr[:700], line=line,
            tokens=sorted(set(_tokens(name, expr))),
        ))
    return results


def build_reuse_index(root: Path, module: str = "") -> dict[str, Any]:
    page_root = root / "src/main/pages"
    roots: list[Path] = []
    if module and (page_root / module).exists():
        roots.append(page_root / module)
    if (page_root / "shared").exists():
        roots.append(page_root / "shared")
    if not roots and page_root.exists():
        roots.append(page_root)
    pages: list[dict[str, Any]] = []
    methods: list[MethodSymbol] = []
    locators: list[LocatorSymbol] = []
    for base in roots:
        for path in sorted(base.rglob("*.ts")):
            if path.name.endswith(".d.ts"):
                continue
            text = _read(path)
            if "class " not in text:
                continue
            cls = _class_name(text, path.stem)
            ms = _method_symbols(path, root, cls, text)
            ls = _locator_symbols(path, root, cls, text)
            methods.extend(ms); locators.extend(ls)
            pages.append({
                "file": _rel(path, root), "class": cls,
                "extends_base_page": bool(re.search(r"extends\s+BasePage\b", text)),
                "method_count": len(ms), "locator_count": len(ls),
                "imports": re.findall(r"from\s+['\"]([^'\"]+)['\"]", text)[:80],
            })
    return {
        "module": module,
        "page_files": pages,
        "method_count": len(methods),
        "locator_count": len(locators),
        "methods": [asdict(x) for x in methods],
        "locators": [asdict(x) for x in locators],
    }



def _locator_repository_symbols(path: Path, root: Path) -> list[LocatorSymbol]:
    text = _read(path, 180_000)
    page_class = re.sub(r'(?i)(?:\.objects|\.locators|\.selectors)$', '', path.stem)
    results: list[LocatorSymbol] = []
    # Common AstraHeal/enterprise locator repository: name: { strategy, value, ... }
    for m in re.finditer(r"(?:^|[\n\{,])\s*([A-Za-z_$][\w$]*)\s*:\s*\{([^{}]{1,900})\}\s*,?", text, re.M):
        name, body = m.group(1), m.group(2)
        if not re.search(r"\b(?:strategy|value|selector|role|testId|label|placeholder|text|xpath|css)\b", body, re.I):
            continue
        expr = re.sub(r'\s+', ' ', '{' + body + '}').strip()
        results.append(LocatorSymbol(
            file=_rel(path, root), page_class=page_class, name=name, expression=expr[:700],
            line=text[:m.start()].count('\n') + 1, tokens=sorted(set(_tokens(name, body))),
        ))
    # Constant selector repositories.
    for m in re.finditer(r"(?:^|\n)\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*([^;\n]+);", text, re.M):
        name, body = m.group(1), m.group(2)
        if not re.search(r"locator|selector|testid|data-|xpath|//|#|\[", body, re.I):
            continue
        results.append(LocatorSymbol(
            file=_rel(path, root), page_class=page_class, name=name,
            expression=re.sub(r'\s+', ' ', body).strip()[:700],
            line=text[:m.start()].count('\n') + 1, tokens=sorted(set(_tokens(name, body))),
        ))
    return results


def build_adaptive_reuse_index(root: Path, layout: dict[str, Any], module: str = '') -> dict[str, Any]:
    page_roots = [root / x for x in (layout.get('page_roots') or []) if (root / x).exists()]
    locator_roots = [root / x for x in (layout.get('locator_roots') or []) if (root / x).exists()]

    # If a module is represented as a child directory, prioritize it plus shared/common roots.
    def scoped(roots: list[Path]) -> list[Path]:
        if not module:
            return roots
        selected: list[Path] = []
        for base in roots:
            if (base / module).exists():
                selected.append(base / module)
                for common in ('shared', 'common'):
                    if (base / common).exists():
                        selected.append(base / common)
            else:
                selected.append(base)
        seen: set[str] = set()
        out: list[Path] = []
        for item in selected:
            key = str(item.resolve())
            if key not in seen:
                seen.add(key); out.append(item)
        return out

    pages: list[dict[str, Any]] = []
    methods: list[MethodSymbol] = []
    locators: list[LocatorSymbol] = []
    seen_files: set[str] = set()
    for base in scoped(page_roots):
        for path in sorted(base.rglob('*.ts')):
            if path.name.endswith('.d.ts'):
                continue
            rel = _rel(path, root)
            if rel in seen_files:
                continue
            seen_files.add(rel)
            raw = _read(path)
            if 'class ' not in raw:
                continue
            cls = _class_name(raw, path.stem)
            ms = _method_symbols(path, root, cls, raw)
            ls = _locator_symbols(path, root, cls, raw)
            methods.extend(ms); locators.extend(ls)
            pages.append({
                'file': rel, 'class': cls,
                'extends_base_page': bool(re.search(r'extends\s+[A-Za-z_$][\w$]*BasePage\b|extends\s+BasePage\b', raw)),
                'method_count': len(ms), 'locator_count': len(ls),
                'imports': re.findall(r"from\s+['\"]([^'\"]+)['\"]", raw)[:80],
            })

    for base in scoped(locator_roots):
        for path in sorted(base.rglob('*.ts')):
            if path.name.endswith('.d.ts'):
                continue
            rel = _rel(path, root)
            raw = _read(path)
            cls = _class_name(raw, path.stem)
            locators.extend(_locator_symbols(path, root, cls, raw))
            locators.extend(_locator_repository_symbols(path, root))

    # Deduplicate locator symbols found by multiple parsers/overlapping roots.
    uniq_locators: dict[tuple[str, str], LocatorSymbol] = {}
    for item in locators:
        uniq_locators[(item.file, item.name)] = item
    return {
        'module': module,
        'page_files': pages,
        'method_count': len(methods),
        'locator_count': len(uniq_locators),
        'methods': [asdict(x) for x in methods],
        'locators': [asdict(x) for x in uniq_locators.values()],
    }


def _adaptive_spec_files(root: Path, layout: dict[str, Any], module: str = '') -> list[Path]:
    test_root = root / str(layout.get('test_root') or 'tests')
    module_root = test_root / module if module and (test_root / module).exists() else test_root
    if not module_root.exists():
        return _all_spec_files(root)
    return sorted(p for p in _safe_files(module_root, SPEC_SUFFIXES))


def _adaptive_spec_style(root: Path, layout: dict[str, Any], module: str) -> dict[str, Any]:
    files = _adaptive_spec_files(root, layout, module)
    fixture_imports: Counter[str] = Counter()
    test_apis: Counter[str] = Counter()
    aliases: Counter[str] = Counter()
    sample_imports: list[dict[str, Any]] = []
    for path in files[:240]:
        raw = _read(path, 100_000)
        imports = re.findall(r"import\s+([\s\S]*?)\s+from\s+['\"]([^'\"]+)['\"]\s*;", raw)
        for clause, source in imports:
            if source.startswith('@') and source != '@playwright/test' and source != '@cucumber/cucumber':
                aliases[source.split('/')[0] + ('/*' if '/' in source else '')] += 1
            if 'fixture' in source.lower() or source == '@playwright/test':
                fixture_imports[source] += 1
            if 'testDetails' in clause:
                test_apis['testDetails'] += 1
            elif re.search(r'\btest\b', clause):
                test_apis['test'] += 1
        if len(sample_imports) < 24:
            sample_imports.append({'file': _rel(path, root), 'imports': [s for _, s in imports[:24]]})
    return {
        'spec_count': len(files),
        'dominant_fixture_import': fixture_imports.most_common(1)[0][0] if fixture_imports else '',
        'fixture_import_counts': dict(fixture_imports),
        'dominant_test_api': test_apis.most_common(1)[0][0] if test_apis else '',
        'test_api_counts': dict(test_apis),
        'alias_usage_counts': dict(aliases),
        'sample_imports': sample_imports,
    }


def _adaptive_spec_reuse_index(root: Path, layout: dict[str, Any], module: str) -> list[dict[str, Any]]:
    files = _adaptive_spec_files(root, layout, module)
    class_to_file: dict[str, str] = {}
    returns: dict[tuple[str, str], str] = {}
    for rel_root in layout.get('page_roots') or []:
        base = root / rel_root
        if not base.exists():
            continue
        for page in _safe_files(base, ('.ts',)):
            raw = _read(page, 180_000)
            cls = _class_name(raw, page.stem)
            class_to_file[cls] = _rel(page, root)
            for m in re.finditer(r"(?:public\s+|protected\s+|private\s+)?async\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*:\s*Promise<\s*([A-Za-z_$][\w$]*)\s*>", raw):
                returns[(cls, m.group(1))] = m.group(2)
    results: list[dict[str, Any]] = []
    for path in files:
        raw = _read(path, 180_000)
        imports: dict[str, str] = {}
        for clause, source in re.findall(r"import\s+([\s\S]*?)\s+from\s+['\"]([^'\"]+)['\"]\s*;", raw):
            for orig, alias in re.findall(r"\b([A-Z][A-Za-z0-9_$]*)\s+as\s+([A-Z][A-Za-z0-9_$]*)\b", clause):
                imports[alias] = source
            stripped = re.sub(r"\b[A-Z][A-Za-z0-9_$]*\s+as\s+[A-Z][A-Za-z0-9_$]*\b", '', clause)
            for name in re.findall(r"\b([A-Z][A-Za-z0-9_$]*)\b", stripped):
                imports[name] = source
        variables: dict[str, dict[str, str]] = {}
        for var, cls in re.findall(r"\b(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*new\s+([A-Z][A-Za-z0-9_$]*)\s*\(", raw):
            variables[var] = {'class': cls, 'import': imports.get(cls, '') or class_to_file.get(cls, '')}
        calls: list[dict[str, Any]] = []
        pattern = re.compile(r"(?:(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*)?await\s+([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)\s*\(")
        for m in pattern.finditer(raw):
            assigned, var, method = m.group(1), m.group(2), m.group(3)
            owner = variables.get(var) or {}
            if not owner:
                continue
            calls.append({'receiver': var, 'page_class': owner.get('class', ''), 'page_import': owner.get('import', ''), 'method': method, 'assigned_to': assigned or '', 'line': raw[:m.start()].count('\n') + 1})
            if assigned:
                return_cls = returns.get((str(owner.get('class') or ''), method), '')
                if return_cls:
                    variables[assigned] = {'class': return_cls, 'import': imports.get(return_cls, '') or class_to_file.get(return_cls, '')}
        titles = re.findall(r"(?:title|testCaseId|featureName)\s*:\s*['\"]([^'\"]+)['\"]", raw)
        # Native Playwright title syntax.
        titles += re.findall(r"\btest(?:\.describe)?\s*\(\s*['\"]([^'\"]+)['\"]", raw)[:20]
        results.append({
            'file': _rel(path, root), 'imports': imports, 'variables': variables, 'calls': calls,
            'titles': titles[:40], 'tokens': sorted(set(_tokens(path.stem, ' '.join(titles), ' '.join(c['method'] for c in calls)))),
        })
    return results


def _spec_style(root: Path, module: str) -> dict[str, Any]:
    spec_root = root / "src/test/specs" / module if module else root / "src/test/specs"
    files = sorted(spec_root.glob("*.spec.ts")) if spec_root.exists() else []
    fixture_imports: Counter[str] = Counter()
    test_apis: Counter[str] = Counter()
    aliases: Counter[str] = Counter()
    sample_imports: list[dict[str, Any]] = []
    for path in files[:200]:
        text = _read(path, 80_000)
        imports = re.findall(r"import\s+([\s\S]*?)\s+from\s+['\"]([^'\"]+)['\"]\s*;", text)
        for clause, source in imports:
            if source.startswith("@"): aliases[source.split("/")[0] + ("/*" if "/" in source else "")] += 1
            if "fixtures" in source or source == "@playwright/test":
                fixture_imports[source] += 1
                if "testDetails" in clause: test_apis["testDetails"] += 1
                elif re.search(r"\btest\b", clause): test_apis["test"] += 1
        if len(sample_imports) < 20:
            sample_imports.append({"file": _rel(path, root), "imports": [s for _, s in imports[:20]]})
    dominant_fixture = fixture_imports.most_common(1)[0][0] if fixture_imports else ""
    dominant_api = test_apis.most_common(1)[0][0] if test_apis else ""
    return {
        "spec_count": len(files),
        "dominant_fixture_import": dominant_fixture,
        "fixture_import_counts": dict(fixture_imports),
        "dominant_test_api": dominant_api,
        "test_api_counts": dict(test_apis),
        "alias_usage_counts": dict(aliases),
        "sample_imports": sample_imports,
    }


def _spec_reuse_index(root: Path, module: str) -> list[dict[str, Any]]:
    spec_root = root / "src/test/specs" / module if module else root / "src/test/specs"
    results: list[dict[str, Any]] = []
    if not spec_root.exists():
        return results
    # Learn page-class return transitions so chained RACPAD flows can be reconstructed
    # from existing specs, e.g. HomePage.clickInventoryTab() -> InventoryMultiListGridPage.
    class_to_file: dict[str, str] = {}
    returns: dict[tuple[str, str], str] = {}
    for page in _safe_files(root / "src/main/pages", (".ts",)) if (root / "src/main/pages").exists() else []:
        text = _read(page, 160_000)
        cls = _class_name(text, page.stem)
        class_to_file[cls] = _rel(page, root)
        for m in re.finditer(r"(?:public\s+|protected\s+|private\s+)?async\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*:\s*Promise<\s*([A-Za-z_$][\w$]*)\s*>", text):
            returns[(cls, m.group(1))] = m.group(2)
    for path in sorted(spec_root.rglob("*.spec.ts")):
        text = _read(path, 180_000)
        imports = {}
        for clause, source in re.findall(r"import\s+([\s\S]*?)\s+from\s+['\"]([^'\"]+)['\"]\s*;", text):
            # Include aliased imports: `MicrosoftLoginPage as LoginPage`.
            for orig, alias in re.findall(r"\b([A-Z][A-Za-z0-9_$]*)\s+as\s+([A-Z][A-Za-z0-9_$]*)\b", clause):
                imports[alias] = source
            stripped = re.sub(r"\b[A-Z][A-Za-z0-9_$]*\s+as\s+[A-Z][A-Za-z0-9_$]*\b", "", clause)
            for name in re.findall(r"\b([A-Z][A-Za-z0-9_$]*)\b", stripped):
                imports[name] = source
        variables: dict[str, dict[str, str]] = {}
        for var, cls in re.findall(r"\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*new\s+([A-Z][A-Za-z0-9_$]*)\s*\(", text):
            variables[var] = {"class": cls, "import": imports.get(cls, "") or class_to_file.get(cls, "")}
        calls: list[dict[str, Any]] = []
        pattern = re.compile(r"(?:(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*)?await\s+([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)\s*\(")
        for m in pattern.finditer(text):
            assigned, var, method = m.group(1), m.group(2), m.group(3)
            owner = variables.get(var) or {}
            if not owner:
                continue
            calls.append({
                "receiver": var, "page_class": owner.get("class", ""), "page_import": owner.get("import", ""),
                "method": method, "assigned_to": assigned or "", "line": text[:m.start()].count("\n") + 1,
            })
            if assigned:
                return_class = returns.get((str(owner.get("class") or ""), method), "")
                if return_class:
                    variables[assigned] = {"class": return_class, "import": imports.get(return_class, "") or class_to_file.get(return_class, "")}
        titles = re.findall(r"(?:title|testCaseId|featureName)\s*:\s*['\"]([^'\"]+)['\"]", text)
        results.append({
            "file": _rel(path, root), "imports": imports, "variables": variables, "calls": calls,
            "titles": titles[:30], "tokens": sorted(set(_tokens(path.stem, " ".join(titles), " ".join(c["method"] for c in calls)))),
        })
    return results

def _rank_analog_specs(specs: list[dict[str, Any]], scenario: dict[str, Any], feature: str) -> list[dict[str, Any]]:
    scenario_text = " ".join([feature, str(scenario.get("title") or ""), str(scenario.get("page") or "")] + [str(x.get("target") or x.get("description") or "") for x in scenario.get("steps") or []])
    st = set(_tokens(scenario_text))
    title_tokens = set(_tokens(str(scenario.get("title") or "")))
    out=[]
    for spec in specs:
        tokens=set(spec.get("tokens") or [])
        file_tokens=set(_tokens(Path(spec.get("file", "")).stem))
        spec_title_tokens=set(_tokens(" ".join(spec.get("titles") or [])))
        overlap=len(st & tokens)
        title_overlap=len(title_tokens & (file_tokens | spec_title_tokens))
        ratio=SequenceMatcher(None, _key(str(scenario.get("title") or "")), _key(" ".join(spec.get("titles") or []) + " " + Path(spec.get("file", "")).stem)).ratio()
        file_ratio=SequenceMatcher(None, _key(str(scenario.get("title") or "")), _key(Path(spec.get("file", "")).stem)).ratio()
        call_count=len(spec.get("calls") or [])
        extra_file_tokens=len(file_tokens - title_tokens - {feature.lower()})
        score=overlap*6 + title_overlap*16 + int(ratio*25) + int(file_ratio*55) - extra_file_tokens*14 - min(35, max(0, call_count-8))
        out.append({"score":score, **spec})
    return sorted(out,key=lambda x:(-x["score"],x.get("file","")))

def _duplicate_ts_js(root: Path) -> list[str]:
    twins: list[str] = []
    for ts in _safe_files(root, (".ts",)):
        if ts.name.endswith(".d.ts"):
            continue
        js = ts.with_suffix(".js")
        if js.exists():
            twins.append(_rel(ts, root))
    return sorted(twins)



def _all_spec_files(root: Path) -> list[Path]:
    return sorted(_safe_files(root, SPEC_SUFFIXES))


def _static_playwright_test_dir(root: Path, configs: list[str]) -> str:
    """Return a static Playwright testDir when it can be read safely.

    Dynamic project/config expressions are intentionally not evaluated. Existing spec
    locations remain the stronger fallback in those repositories.
    """
    for name in configs:
        raw = _read(root / name, 240_000)
        m = re.search(r"\btestDir\s*:\s*['\"]([^'\"]+)['\"]", raw)
        if m:
            value = m.group(1).replace('\\', '/').strip()
            while value.startswith('./'):
                value = value[2:]
            return value.rstrip('/') or '.'
    return ''


def _common_parent(root: Path, files: list[Path]) -> str:
    if not files:
        return ''
    try:
        import os
        common = Path(os.path.commonpath([str(p.parent.resolve()) for p in files]))
        return _rel(common, root)
    except Exception:
        return ''


def _existing_dirs(root: Path, candidates: list[str]) -> list[str]:
    out: list[str] = []
    for rel in candidates:
        p = root / rel
        if p.exists() and p.is_dir():
            out.append(rel.replace('\\', '/').strip('/'))
    return out


def _discover_step_definition_dirs(root: Path) -> list[str]:
    fixed = _existing_dirs(root, [
        'features/step-definitions', 'features/steps', 'step-definitions', 'steps',
        'src/steps', 'src/step-definitions', 'src/features/steps', 'src/features/step-definitions',
        'src/test/step-definitions', 'src/test/steps', 'src/test/features/step-definitions',
        'tests/step-definitions', 'tests/steps',
    ])
    found = set(fixed)
    for path in _safe_files(root, ('.ts', '.tsx', '.js', '.mjs', '.cjs')):
        low = path.name.lower()
        parts = [x.lower() for x in path.relative_to(root).parts]
        if low.endswith(('.steps.ts', '.steps.js', '.step.ts', '.step.js')) or 'step-definitions' in parts or 'steps' in parts:
            found.add(_rel(path.parent, root))
    return sorted(x for x in found if x and x != '.')


def _discover_feature_dirs(root: Path) -> list[str]:
    features = [p for p in _safe_files(root) if p.suffix.lower() == '.feature']
    if not features:
        return _existing_dirs(root, ['features', 'src/features', 'src/test/features', 'tests/features'])
    parents = Counter(_rel(p.parent, root) for p in features)
    return [name for name, _ in parents.most_common(20)]


def _discover_layout(root: Path, package: dict[str, Any], aliases: dict[str, list[str]], configs: list[str], cucumber: dict[str, Any]) -> dict[str, Any]:
    specs = _all_spec_files(root)
    static_test_dir = _static_playwright_test_dir(root, configs)
    test_root = static_test_dir if static_test_dir and (root / static_test_dir).exists() else _common_parent(root, specs)
    if not test_root:
        for candidate in ('tests', 'test', 'src/test/specs', 'src/tests', 'e2e'):
            if (root / candidate).exists():
                test_root = candidate
                break
    if not test_root:
        test_root = 'tests'

    page_roots = _existing_dirs(root, [
        'src/main/pages', 'src/pages', 'src/page-objects', 'src/pageObjects',
        'pages', 'page-objects', 'page_objects', 'screens',
    ])
    locator_roots = _existing_dirs(root, [
        'src/main/locators', 'src/locators', 'src/selectors', 'src/pageObjects',
        'locators', 'selectors', 'pageObjects', 'page-objects/locators',
    ])

    # A common enterprise flavor keeps actions under pages/ and locator declarations
    # under pageObjects/. Do not classify pageObjects as a second action layer then.
    if 'pages' in page_roots and 'pageObjects' in locator_roots:
        page_roots = [p for p in page_roots if p != 'pageObjects']
    if 'src/main/pages' in page_roots and 'src/pageObjects' in locator_roots:
        page_roots = [p for p in page_roots if p != 'src/pageObjects']

    # Learn unconventional page/locator locations from file naming and source shape.
    page_dir_scores: Counter[str] = Counter()
    locator_dir_scores: Counter[str] = Counter()
    support_parent_names = {'base','world','hooks','hook','steps','step-definitions','support','utils','util','helpers','helper','config','fixtures','fixture','testdata','test-data'}
    for path in _safe_files(root, ('.ts', '.tsx')):
        text = _read(path, 80_000)
        rel = _rel(path, root)
        low = rel.lower()
        parent_name = path.parent.name.lower()
        if parent_name not in support_parent_names and re.search(r'\b(?:export\s+)?class\s+[A-Za-z_$][\w$]*', text):
            if re.search(r"from\s+['\"]@playwright/test['\"]", text) or re.search(r'\b(?:Page|Locator)\b', text):
                if any(token in low for token in ('page', 'screen', 'view')):
                    page_dir_scores[_rel(path.parent, root)] += 3
        if parent_name not in support_parent_names and path.name.lower().endswith(('.objects.ts', '.locators.ts', '.selectors.ts')):
            locator_dir_scores[_rel(path.parent, root)] += 6
        if parent_name not in support_parent_names and re.search(r'\b(?:getByRole|getByTestId|getByLabel|getByPlaceholder|locator)\s*\(', text) and any(token in low for token in ('locator', 'selector', 'object')):
            if parent_name not in {'strategies', 'strategy'}:
                locator_dir_scores[_rel(path.parent, root)] += 2
    for rel, _ in page_dir_scores.most_common(8):
        if rel not in page_roots and rel not in locator_roots:
            page_roots.append(rel)
    for rel, _ in locator_dir_scores.most_common(8):
        if rel not in locator_roots:
            locator_roots.append(rel)

    fixture_roots = _existing_dirs(root, [
        'fixtures', 'tests/fixtures', 'test/fixtures', 'src/test/fixtures',
        'src/test/resources/fixtures', 'src/fixtures',
    ])
    data_roots = _existing_dirs(root, [
        'testData', 'test-data', 'data', 'tests/data', 'tests/testData',
        'src/test/resources/testData', 'src/test/data', 'src/testData',
    ])
    feature_roots = list(cucumber.get('feature_roots') or []) or _discover_feature_dirs(root)
    step_roots = list(cucumber.get('step_definition_dirs') or []) or _discover_step_definition_dirs(root)

    custom_fixture = False
    alias_usage = False
    for path in specs[:120]:
        raw = _read(path, 80_000)
        if re.search(r"from\s+['\"][^'\"]*(?:fixture|fixtures)[^'\"]*['\"]", raw, re.I):
            custom_fixture = True
        for source in re.findall(r"from\s+['\"]([^'\"]+)['\"]", raw):
            if source.startswith('@') and source not in {'@playwright/test', '@cucumber/cucumber'}:
                alias_usage = True

    spec_subdirs: list[str] = []
    base = root / test_root
    if base.exists():
        spec_subdirs = sorted({p.relative_to(base).parts[0] for p in specs if p.is_relative_to(base) and len(p.relative_to(base).parts) > 1})

    enterprise_signals = bool(test_root.startswith('src/') or custom_fixture or alias_usage or len(aliases) >= 2)
    if page_roots and locator_roots:
        architecture = 'layered_pom'
        locator_ownership = 'locator_repository'
    elif page_roots:
        architecture = 'pom'
        locator_ownership = 'page_class'
    elif enterprise_signals:
        architecture = 'enterprise'
        locator_ownership = 'discovered_existing_layer_or_spec'
    else:
        architecture = 'simple'
        locator_ownership = 'spec'
    complexity = 'enterprise' if enterprise_signals else 'standard'

    has_specs = bool(specs)
    cucumber_ready = bool(cucumber.get('ready'))
    if cucumber_ready and has_specs:
        runner_mode = 'hybrid'
    elif cucumber_ready:
        runner_mode = 'cucumber_js'
    else:
        runner_mode = 'playwright_test'

    generated_subdir = f"{test_root.rstrip('/')}/generated"
    recommended_spec_root = generated_subdir if (root / generated_subdir).exists() else test_root

    return {
        'runner_mode': runner_mode,
        'architecture': architecture,
        'complexity': complexity,
        'enterprise_signals': enterprise_signals,
        'language': 'typescript',
        'test_root': test_root,
        'recommended_spec_root': recommended_spec_root,
        'static_config_test_dir': static_test_dir,
        'spec_count': len(specs),
        'sample_specs': [_rel(p, root) for p in specs[:30]],
        'spec_subdirectories': spec_subdirs[:80],
        'page_roots': page_roots,
        'locator_roots': locator_roots,
        'fixture_roots': fixture_roots,
        'test_data_roots': data_roots,
        'feature_roots': feature_roots,
        'step_definition_roots': step_roots,
        'cucumber_config': cucumber.get('config_contract') or {},
        'cucumber_world_roots': cucumber.get('world_roots') or [],
        'cucumber_hook_roots': cucumber.get('hook_roots') or [],
        'cucumber_support_roots': cucumber.get('support_roots') or [],
        'cucumber_world_files': cucumber.get('world_files') or [],
        'cucumber_hook_files': cucumber.get('hook_files') or [],
        'locator_ownership': locator_ownership,
        'custom_fixture_detected': custom_fixture,
        'path_alias_usage_detected': alias_usage,
        'native_cucumber': cucumber_ready,
    }


def _generic_module_resolution(root: Path, layout: dict[str, Any], module_hint: str = '', feature: str = '') -> dict[str, Any]:
    test_root = str(layout.get('test_root') or '')
    base = root / test_root
    candidates = list(layout.get('spec_subdirectories') or [])
    wanted = _key(module_hint or feature)
    if not candidates:
        return {'module': '', 'reason': 'flat_or_unmodular_framework', 'candidates': []}
    exact = next((m for m in candidates if wanted and _key(m) == wanted), '')
    if exact:
        return {'module': exact, 'reason': 'exact_normalized_module_match', 'candidates': candidates}
    scored: list[tuple[int, str]] = []
    for item in candidates:
        ik = _key(item)
        score = 0
        if wanted and wanted in ik:
            score += 20
        score += sum(5 for token in _tokens(module_hint, feature) if _key(token) in ik)
        if score:
            scored.append((score, item))
    scored.sort(key=lambda x: (-x[0], x[1].lower()))
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return {'module': scored[0][1], 'reason': 'semantic_module_match', 'candidates': candidates, 'scores': scored[:10]}
    return {'module': '', 'reason': 'ambiguous_or_flat_module', 'candidates': candidates, 'scores': scored[:10]}


def _family_from_layout(layout: dict[str, Any], racpad: bool) -> str:
    if racpad:
        return 'racpad_enterprise_playwright'
    architecture = str(layout.get('architecture') or 'simple')
    complexity = str(layout.get('complexity') or 'standard')
    runner = str(layout.get('runner_mode') or 'playwright_test')
    base_map = {
        'simple': 'simple',
        'pom': 'pom',
        'layered_pom': 'layered_pom',
        'enterprise': 'enterprise',
    }
    base = base_map.get(architecture, 'playwright')
    if complexity == 'enterprise' and architecture in {'pom', 'layered_pom'}:
        base = f'enterprise_{base}'
    if runner == 'cucumber_js':
        return f'cucumber_{base}_playwright'
    if runner == 'hybrid':
        return f'hybrid_{base}_playwright'
    return f'{base}_playwright' if base != 'playwright' else 'playwright_typescript'



def _cucumber_step_index(root: Path, layout: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for rel_root in layout.get('step_definition_roots') or []:
        base = root / rel_root
        if not base.exists():
            continue
        for path in _safe_files(base, ('.ts', '.tsx', '.js', '.mjs', '.cjs')):
            rel = _rel(path, root)
            if rel in seen_files:
                continue
            seen_files.add(rel)
            raw = _read(path, 180_000)
            # String/Cucumber-expression form.
            for m in re.finditer(r"\b(Given|When|Then)\s*\(\s*(['\"])(.*?)\2\s*,", raw, re.S):
                expression = re.sub(r'\s+', ' ', m.group(3)).strip()
                results.append({
                    'file': rel, 'keyword': m.group(1), 'expression': expression,
                    'line': raw[:m.start()].count('\n') + 1,
                    'tokens': sorted(set(_tokens(expression))),
                })
            # Regex form: Given(/^...$/, ...)
            for m in re.finditer(r"\b(Given|When|Then)\s*\(\s*/([^/]{1,500})/[a-z]*\s*,", raw, re.S):
                expression = '/' + re.sub(r'\s+', ' ', m.group(2)).strip() + '/'
                results.append({
                    'file': rel, 'keyword': m.group(1), 'expression': expression,
                    'line': raw[:m.start()].count('\n') + 1,
                    'tokens': sorted(set(_tokens(expression))),
                })
    return results


def _feature_blueprints(root: Path, layout: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rel_root in layout.get('feature_roots') or []:
        base = root / rel_root
        if not base.exists():
            continue
        for path in _safe_files(base):
            if path.suffix.lower() != '.feature':
                continue
            rel = _rel(path, root)
            if rel in seen:
                continue
            seen.add(rel)
            raw = _read(path, 120_000)
            scenarios = re.findall(r'^\s*(?:Scenario|Scenario Outline)\s*:\s*(.+)$', raw, re.M)
            steps = re.findall(r'^\s*(Given|When|Then|And|But)\s+(.+)$', raw, re.M)
            out.append({
                'file': rel,
                'scenarios': scenarios[:40],
                'steps': [{'keyword': k, 'text': s.strip()} for k, s in steps[:120]],
                'tokens': sorted(set(_tokens(path.stem, ' '.join(scenarios), ' '.join(s for _, s in steps)))),
            })
    return out


def _detect_racpad(root: Path, aliases: dict[str, list[str]]) -> bool:
    required = [
        root / "src/main/pages", root / "src/test/specs", root / "src/test/resources/fixtures",
        root / "src/test/resources/testData", root / "src/main/config/environment.ts",
    ]
    alias_keys = set(aliases)
    return all(p.exists() for p in required) and {"@pages/*", "@fixtures/*", "@testData/*", "@config/*"}.issubset(alias_keys)


def analyze_framework(framework_path: str | Path, module_hint: str = "", feature: str = "", *, persist: bool = False) -> dict[str, Any]:
    root = Path(framework_path).expanduser().resolve()
    if not root.exists():
        return {"ok": False, "error": f"Framework path does not exist: {root}"}

    aliases = _tsconfig_aliases(root)
    package = _package_json(root)
    configs = _playwright_configs(root)
    cucumber = _cucumber_state(root, package)
    racpad = _detect_racpad(root, aliases)
    layout = _discover_layout(root, package, aliases, configs, cucumber)

    if racpad:
        layout['architecture'] = 'racpad'
        layout['test_root'] = 'src/test/specs'
        layout['recommended_spec_root'] = 'src/test/specs'
        layout['page_roots'] = ['src/main/pages']
        layout['locator_roots'] = []
        layout['fixture_roots'] = ['src/test/resources/fixtures']
        layout['test_data_roots'] = ['src/test/resources/testData']
        layout['locator_ownership'] = 'page_class'
        module_resolution = resolve_module(root, module_hint, feature)
    else:
        module_resolution = _generic_module_resolution(root, layout, module_hint, feature)
    module = str(module_resolution.get('module') or '')
    module_dirs = _module_dirs(root) if racpad else {
        'specs': list(layout.get('spec_subdirectories') or []),
        'pages': [], 'fixtures': [], 'data_loaders': [], 'test_data': [], 'test_suites': [],
    }

    family = _family_from_layout(layout, racpad)
    if racpad:
        reuse = build_reuse_index(root, module)
        style = _spec_style(root, module)
        spec_reuse_index = _spec_reuse_index(root, module)
        expected_spec_root = f'src/test/specs/{module}' if module else 'src/test/specs/<module>'
        expected_page_root = f'src/main/pages/{module}' if module else 'src/main/pages/<module>'
        fixture_root = f'src/test/resources/fixtures/{module}' if module else 'src/test/resources/fixtures/<module>'
        data_loader_root = f'src/test/resources/data-loader/{module}' if module else 'src/test/resources/data-loader/<module>'
        test_data_root = f'src/test/resources/testData/{module}' if module else 'src/test/resources/testData/<module>'
        test_suite_root = f'src/test/resources/testSuites/{module}' if module else 'src/test/resources/testSuites/<module>'
    else:
        reuse = build_adaptive_reuse_index(root, layout, module)
        style = _adaptive_spec_style(root, layout, module)
        spec_reuse_index = _adaptive_spec_reuse_index(root, layout, module)
        test_root = str(layout.get('recommended_spec_root') or layout.get('test_root') or 'tests')
        module_candidate = Path(test_root) / module if module else Path(test_root)
        if module and (root / module_candidate).exists():
            expected_spec_root = module_candidate.as_posix()
        else:
            expected_spec_root = test_root
        page_roots = list(layout.get('page_roots') or [])
        page_candidates = []
        for rel in page_roots:
            if module and (root / rel / module).exists():
                page_candidates.append((Path(rel) / module).as_posix())
            else:
                page_candidates.append(rel)
        expected_page_root = page_candidates[0] if page_candidates else ''
        fixture_roots = list(layout.get('fixture_roots') or [])
        fixture_root = fixture_roots[0] if fixture_roots else ''
        data_roots = list(layout.get('test_data_roots') or [])
        test_data_root = data_roots[0] if data_roots else ''
        data_loader_root = ''
        test_suite_root = ''

    config_text = "\n".join(_read(root / c, 200_000) for c in configs)
    dynamic_child_projects = bool(re.search(r"readdirSync\s*\(", config_text) and re.search(r"projects\s*:", config_text) and re.search(r"testDir\s*:\s*path\.(?:join|resolve)", config_text))

    architecture = str(layout.get('architecture') or 'simple')
    rule_profiles: list[str] = []
    if racpad:
        rule_profiles.append('racpad')
    else:
        rule_profiles.append({
            'simple': 'simple', 'pom': 'pom', 'layered_pom': 'layered-pom', 'enterprise': 'enterprise',
        }.get(architecture, 'simple'))
        if layout.get('complexity') == 'enterprise' and architecture in {'pom', 'layered_pom'}:
            rule_profiles.append('enterprise')
    if layout.get('runner_mode') in {'cucumber_js', 'hybrid'}:
        rule_profiles.append('cucumber')

    contract = {
        'runner_mode': layout.get('runner_mode'),
        'architecture': architecture,
        'complexity': layout.get('complexity'),
        'family': family,
        'module': module,
        'spec_root': expected_spec_root,
        'test_root': layout.get('test_root'),
        'page_roots': layout.get('page_roots') or [],
        'recommended_page_root': expected_page_root,
        'locator_roots': layout.get('locator_roots') or [],
        'locator_ownership': layout.get('locator_ownership'),
        'fixture_roots': layout.get('fixture_roots') or [],
        'test_data_roots': layout.get('test_data_roots') or [],
        'feature_roots': layout.get('feature_roots') or [],
        'step_definition_roots': layout.get('step_definition_roots') or [],
        'cucumber_config': layout.get('cucumber_config') or {},
        'cucumber_world_roots': layout.get('cucumber_world_roots') or [],
        'cucumber_hook_roots': layout.get('cucumber_hook_roots') or [],
        'cucumber_support_roots': layout.get('cucumber_support_roots') or [],
        'cucumber_world_files': layout.get('cucumber_world_files') or [],
        'cucumber_hook_files': layout.get('cucumber_hook_files') or [],
        'native_cucumber': layout.get('native_cucumber'),
        'preserve_aliases': bool(aliases),
        'rule_profiles': rule_profiles,
        'spec_subdirectories': layout.get('spec_subdirectories') or [],
        'module_required': bool(racpad or (layout.get('complexity') == 'enterprise' and len(layout.get('spec_subdirectories') or []) > 1)),
    }

    twins = _duplicate_ts_js(root)
    profile = {
        "ok": True,
        "schema_version": "astraheal.framework-understanding/v3",
        "framework_path": str(root),
        "family": family,
        "flavor": architecture,
        "runner_mode": layout.get('runner_mode'),
        "framework_contract": contract,
        "layout_discovery": layout,
        "racpad_signature": racpad,
        "module_resolution": module_resolution,
        "module": module,
        "module_directories": module_dirs,
        "playwright_configs": configs,
        "dynamic_child_projects": dynamic_child_projects,
        "expected_spec_root": expected_spec_root,
        "expected_page_root": expected_page_root,
        "shared_page_root": "src/main/pages/shared" if (root / "src/main/pages/shared").exists() else "",
        "fixture_root": fixture_root,
        "data_loader_root": data_loader_root,
        "test_data_root": test_data_root,
        "test_suite_root": test_suite_root,
        "tsconfig_aliases": aliases,
        "spec_style": style,
        "reuse_index": reuse,
        "spec_reuse_index": spec_reuse_index,
        "cucumber": cucumber,
        "cucumber_step_index": _cucumber_step_index(root, layout),
        "feature_reuse_index": _feature_blueprints(root, layout),
        "typescript_javascript_twins": twins,
        "typescript_javascript_twin_count": len(twins),
        "package": {
            "name": package.get("name"), "version": package.get("version"),
            "scripts": package.get("scripts") or {},
            "playwright_version": ((package.get("devDependencies") or {}).get("@playwright/test") or (package.get("dependencies") or {}).get("@playwright/test") or (package.get("devDependencies") or {}).get("playwright") or (package.get("dependencies") or {}).get("playwright") or ""),
            "cucumber_version": ((package.get("devDependencies") or {}).get("@cucumber/cucumber") or (package.get("dependencies") or {}).get("@cucumber/cucumber") or ""),
            "node_engine": ((package.get("engines") or {}).get("node") or ""),
        },
        "rules": load_rules(),
        "rule_profiles_applied": rule_profiles,
    }
    profile["standards_advice"] = standards_advice(profile)
    if persist:
        safe_name = _key(root.name) or "framework"
        out = ARTIFACTS / "framework-profiles" / f"{safe_name}-{module or 'auto'}.json"
        write_json(out, profile)
        profile["profile_artifact"] = str(out)
    return profile


def standards_advice(profile: dict[str, Any]) -> dict[str, Any]:
    if not profile.get("ok"):
        return {"ok": False, "recommendations": []}
    recs: list[dict[str, Any]] = []
    twins = profile.get("typescript_javascript_twins") or []
    if twins:
        recs.append({
            "severity": "high", "id": "stale-js-beside-ts", "auto_apply": False,
            "title": "Remove or isolate emitted JavaScript beside TypeScript source after human review",
            "reason": "Same-stem .js/.ts files can let Node or tooling resolve stale JavaScript that no longer matches TypeScript aliases/imports.",
            "examples": twins[:20],
            "suggested_change": "Use TypeScript directly for Playwright, set noEmit for test typechecking or emit to a dedicated outDir, and remove stale src/**/*.js only after confirming they are generated artifacts.",
        })
    configs = profile.get("playwright_configs") or []
    if "playwright.config.ts" in configs and "playwright.config.js" in configs:
        recs.append({
            "severity": "high", "id": "duplicate-playwright-config", "auto_apply": False,
            "title": "Keep one authoritative Playwright config or invoke an explicit config",
            "reason": "Parallel JS and TS Playwright configs create ambiguity and can preserve stale path/config behavior.",
            "suggested_change": "Prefer playwright.config.ts; archive/remove the emitted JS copy after approval, or make scripts pass --config explicitly.",
        })
    cucumber = profile.get("cucumber") or {}
    if not cucumber.get("runtime_dependency_present"):
        recs.append({
            "severity": "info", "id": "cucumber-not-installed", "auto_apply": False,
            "title": "BDD/Cucumber is not currently a native runtime in this repository",
            "reason": "No @cucumber/cucumber dependency, Cucumber config, or .feature files were detected.",
            "suggested_change": "If native Gherkin execution is required, generate a proposal for CucumberJS dependency/config/features/step-definitions. Do not change package/config files without FRAMEWORK_UPDATE_APPROVED.",
        })
    if profile.get("racpad_signature"):
        env_path = Path(profile.get("framework_path") or "") / "src/main/config/environment.ts"
        env_text = _read(env_path, 120_000) if env_path.exists() else ""
        if re.search(r"password[^\n]{0,160}\|\|\s*['\"][^'\"]+['\"]", env_text, re.I) or re.search(r"resolvePin[\s\S]{0,400}\|\|\s*['\"][0-9]+['\"]", env_text):
            recs.append({
                "severity": "high", "id": "credential-defaults-in-environment-resolver", "auto_apply": False,
                "title": "Remove credential/PIN fallback literals from environment resolution after security review",
                "reason": "Authentication secrets and PIN-like values should be supplied by secret management/environment rather than source-code defaults.",
                "suggested_change": "Make missing secure inputs fail explicitly and source values from the existing runtime secret mechanism. Apply only as a reviewed framework-foundation change.",
            })
    aliases = profile.get("tsconfig_aliases") or {}
    if profile.get("racpad_signature") and "@base/*" not in aliases:
        recs.append({"severity": "medium", "id": "missing-base-alias", "auto_apply": False, "title": "Review BasePage alias consistency", "reason": "RACPAD-style page classes normally share a stable @base/* contract.", "suggested_change": "Align tsconfig aliases and imports only after checking all existing page classes."})
    recs.append({
        "severity": "policy", "id": "framework-foundation-gate", "auto_apply": False,
        "title": "Treat package/config/BasePage/fixture/reporters as proposal-only changes",
        "reason": "These files affect every suite and should not be silently modified during testcase generation.",
        "approval_token": "FRAMEWORK_UPDATE_APPROVED",
    })
    return {"ok": True, "recommendations": recs}


def _score_symbol(symbol: dict[str, Any], tokens: list[str], action: str = "", target: str = "") -> int:
    """Score reuse evidence conservatively.

    v1.1 gave any same-action method enough points to be selected, which could make an
    unrelated `clickSomething()` from another page look reusable. v1.2 requires semantic
    target/name evidence; method-body overlap is supporting evidence only.
    """
    name = str(symbol.get('name') or '')
    nk = _key(name)
    target_tokens = set(_tokens(target))
    name_tokens = set(_tokens(name))
    evidence_tokens = set(symbol.get('tokens') or _tokens(name, symbol.get('body_excerpt',''), symbol.get('expression','')))
    score = 0

    # Strongest signal: the target words are represented in the symbol name.
    score += len(target_tokens & name_tokens) * 22
    # Supporting body/expression evidence is deliberately weak.
    score += len(set(tokens) & evidence_tokens) * 2

    tk = _key(re.sub(r"^(click|fill|enter|type|select|choose|verify|validate|assert|open|navigate|go to)\s+", "", target.strip(), flags=re.I))
    action_key = _key(action)
    desired = action_key + tk
    if tk and nk == desired:
        score += 120
    elif tk and (nk.endswith(tk) or tk in nk):
        score += 60

    synonyms = {
        'click': ('click','open','select','choose'), 'fill': ('fill','enter','type','set'),
        'enter': ('fill','enter','type','set'), 'verify': ('verify','expect','is','has','get','wait'),
        'assert': ('verify','expect','is','has','get','wait'), 'navigate': ('goto','open','navigate'),
        'open': ('goto','open','navigate'), 'goto': ('goto','open','navigate'),
    }
    action_match = any(nk.startswith(s) for s in synonyms.get(action.lower(), ()))
    if action_match:
        score += 4

    # A generic same-action method with no target/name relationship is not reusable.
    if target_tokens and not (target_tokens & name_tokens) and not (tk and tk in nk):
        score -= 14

    if any(x in nk for x in ('dropdown','list','grid')) and not any(x in _key(target) for x in ('dropdown','list','grid')):
        score -= 18
    return score


def _page_affinity(symbol: dict[str, Any], scenario_tokens: list[str]) -> int:
    owner_tokens = set(_tokens(str(symbol.get('file') or ''), str(symbol.get('page_class') or '')))
    return len(owner_tokens & set(scenario_tokens)) * 8



def _step_definition_filename_hint(root: Path, step_roots: list[str], stem: str) -> str:
    names: list[str] = []
    for rel in step_roots[:4]:
        base = root / rel
        if not base.exists():
            continue
        for path in list(base.rglob('*.ts'))[:120]:
            names.append(path.name)
    pascal_steps = sum(1 for n in names if re.match(r'^[A-Z][A-Za-z0-9]*Steps\.ts$', n))
    dotted_steps = sum(1 for n in names if n.lower().endswith('.steps.ts'))
    if pascal_steps > dotted_steps:
        return f'{_pascal_name(stem)}Steps.ts'
    return f'{_user_spec_stem(stem)}.steps.ts'


def _cucumber_generation_contract(root: Path, contract: dict[str, Any], stem: str) -> dict[str, Any]:
    feature_roots = list(contract.get('feature_roots') or [])
    step_roots = list(contract.get('step_definition_roots') or [])
    feature_root = feature_roots[0] if feature_roots else 'features'
    step_root = step_roots[0] if step_roots else 'features/step-definitions'
    feature_filename = f'{_user_spec_stem(stem)}.feature'
    step_filename = _step_definition_filename_hint(root, step_roots, stem)
    return {
        'native_cucumber': bool(contract.get('native_cucumber')),
        'feature_roots': feature_roots,
        'step_definition_roots': step_roots,
        'world_roots': list(contract.get('cucumber_world_roots') or []),
        'hook_roots': list(contract.get('cucumber_hook_roots') or []),
        'support_roots': list(contract.get('cucumber_support_roots') or []),
        'config': contract.get('cucumber_config') or {},
        'expected_feature_path': f"{feature_root.rstrip('/')}/{feature_filename}" if feature_root else feature_filename,
        'recommended_step_root': step_root,
        'new_step_filename_hint': step_filename,
        'preserve_existing_world_hooks': bool(contract.get('cucumber_world_roots') or contract.get('cucumber_hook_roots')),
        'reuse_existing_step_definitions_first': True,
    }

def build_generation_plan(framework_path: str | Path, feature: str, scenarios: list[dict[str, Any]], module_hint: str = "", spec_name: str = "") -> dict[str, Any]:
    profile = analyze_framework(framework_path, module_hint=module_hint, feature=feature, persist=True)
    if not profile.get("ok"):
        return profile
    root = Path(profile["framework_path"])
    module = str(profile.get("module") or "")
    contract = profile.get('framework_contract') or {}
    if contract.get('module_required') and not module:
        return {
            "ok": False,
            "needs_user_input": True,
            "framework_profile": profile,
            "message": (
                f"{profile.get('family')} uses multiple module/spec directories and module resolution is ambiguous. "
                "Pass --module-name using an existing target module so AstraHeal does not place code in the wrong area."
            ),
            'candidates': (profile.get('module_resolution') or {}).get('candidates', []),
        }

    reuse = profile.get("reuse_index") or {}
    methods = reuse.get("methods") or []
    locators = reuse.get("locators") or []
    spec_blueprints = profile.get("spec_reuse_index") or []
    cucumber_steps = profile.get("cucumber_step_index") or []
    feature_blueprints = profile.get("feature_reuse_index") or []
    scenario_plans: list[dict[str, Any]] = []
    all_page_files = [p.get("file") for p in reuse.get("page_files") or [] if p.get("file")]
    for scenario in scenarios:
        steps_out: list[dict[str, Any]] = []
        scenario_tokens = _tokens(feature, scenario.get("title", ""), scenario.get("page", ""))
        page_scores: Counter[str] = Counter()
        analogs = _rank_analog_specs(spec_blueprints, scenario, feature)
        for step in scenario.get("steps") or []:
            action = str(step.get("action") or "perform").lower()
            target = str(step.get("target") or step.get("description") or "")
            tokens = sorted(set(scenario_tokens + _tokens(target, step.get("description", ""))))
            ranked_methods = sorted(
                ({"score": _score_symbol(m, tokens, action, target) + _page_affinity(m, scenario_tokens), **m} for m in methods),
                key=lambda x: (-x["score"], x.get("file", ""), x.get("line", 0)),
            )
            ranked_locators = sorted(
                ({"score": _score_symbol(l, tokens, action, target) + _page_affinity(l, scenario_tokens), **l} for l in locators),
                key=lambda x: (-x["score"], x.get("file", ""), x.get("line", 0)),
            )
            ranked_cucumber_steps = sorted(
                ({"score": sum(5 for token in tokens if token in set(item.get('tokens') or [])), **item} for item in cucumber_steps),
                key=lambda x: (-x['score'], x.get('file',''), x.get('line',0)),
            )
            best_cucumber_step = ranked_cucumber_steps[0] if ranked_cucumber_steps and ranked_cucumber_steps[0]['score'] >= 10 else None
            best_method = ranked_methods[0] if ranked_methods and ranked_methods[0]["score"] >= 16 else None
            best_locator = ranked_locators[0] if ranked_locators and ranked_locators[0]["score"] >= 16 else None
            if best_method:
                page_scores[best_method["file"]] += best_method["score"]
            if best_locator and str(contract.get('locator_ownership')) == 'page_class':
                page_scores[best_locator["file"]] += max(1, best_locator["score"] // 2)
            decision = 'reuse_method' if best_method else 'reuse_locator_and_add_method' if best_locator else 'browser_ground_then_add_minimum_reusable_code'
            steps_out.append({
                "step_index": len(steps_out) + 1,
                "action": action,
                "target": target,
                "reuse_step_definition": best_cucumber_step,
                "reuse_method": best_method,
                "reuse_locator": best_locator,
                "top_step_definition_candidates": ranked_cucumber_steps[:5],
                "top_method_candidates": ranked_methods[:5],
                "top_locator_candidates": ranked_locators[:5],
                "recommended_page_file": (best_method or (best_locator if contract.get('locator_ownership') == 'page_class' else {}) or {}).get("file", ""),
                "locator_ownership": contract.get('locator_ownership'),
                "decision": decision,
            })
        recommended_page = page_scores.most_common(1)[0][0] if page_scores else ""
        if not recommended_page and len(all_page_files) == 1:
            recommended_page = all_page_files[0]
        distinct_pages = sorted(set(str(x.get("recommended_page_file") or "") for x in steps_out if x.get("recommended_page_file")))

        credential_steps = [x["step_index"] for x in steps_out if re.search(r"username|user name|password|credential|sign[ -]?in", str(x.get("target") or ""), re.I)]
        login_method = next((m for m in methods if _key(str(m.get('name') or '')) in {'login', 'signin', 'authenticate', 'logintoapplication'}), None)
        composite_reuse: list[dict[str, Any]] = []
        if login_method and len(credential_steps) >= 2:
            composite_reuse.append({
                "covers_steps": credential_steps,
                "method": login_method,
                "argument_source": "reuse existing framework credential/test-data contract",
                "decision": "reuse_composite_login_method",
            })

        scenario_plans.append({
            "scenario_id": scenario.get("id"),
            "title": scenario.get("title"),
            "recommended_page_file": recommended_page if len(distinct_pages) <= 1 else "",
            "multi_page_flow": len(distinct_pages) > 1,
            "page_files_in_step_plan": distinct_pages,
            "composite_reuse": composite_reuse,
            "analog_spec_candidates": analogs[:5],
            "best_analog_spec": analogs[0] if analogs and analogs[0].get("score", 0) >= 12 else {},
            "steps": steps_out,
        })

    rule_files = ['rules/playwright-core.yaml'] + [f'rules/profiles/{name}.yaml' for name in (profile.get('rule_profiles_applied') or [])]
    spec_stem = _user_spec_stem(spec_name or feature)
    spec_filename = f"{spec_stem}.spec.ts"
    resolved_spec_dir = _resolve_template_path(str(profile.get("expected_spec_root") or ''), module)
    expected_spec_path = f"{resolved_spec_dir}/{spec_filename}" if resolved_spec_dir and '<module>' not in resolved_spec_dir and '{module}' not in resolved_spec_dir else spec_filename
    support_base = _pascal_name(spec_stem)
    naming = {
        "user_spec_name": str(spec_name or feature),
        "spec_stem": spec_stem,
        "spec_filename": spec_filename,
        "expected_spec_path": expected_spec_path,
        "group_all_scenarios_in_one_spec": True,
        "split_scenarios": False,
        "new_page_basename": f"{support_base}Page",
        "new_locator_basename": f"{support_base}Page",
        "new_page_filename_hint": f"{support_base}Page.ts",
        "new_locator_filename_hint": f"{support_base}Page.objects.ts",
        "reuse_existing_support_files_before_creating_derived_files": True,
    }
    cucumber_generation = _cucumber_generation_contract(root, contract, spec_stem)
    plan = {
        "ok": True,
        "schema_version": "astraheal.codegen-plan/v3",
        "framework_path": str(root),
        "feature": feature,
        "spec_name": spec_stem,
        "generation_naming": naming,
        "module": module,
        "framework_family": profile.get("family"),
        "framework_flavor": profile.get('flavor'),
        "runner_mode": profile.get('runner_mode'),
        "framework_contract": contract,
        "spec_directory": profile.get("expected_spec_root"),
        "page_directory": profile.get("expected_page_root"),
        "locator_directories": contract.get('locator_roots') or [],
        "feature_directories": contract.get('feature_roots') or [],
        "step_definition_directories": contract.get('step_definition_roots') or [],
        "cucumber_generation_contract": cucumber_generation,
        "fixture_import": (profile.get("spec_style") or {}).get("dominant_fixture_import"),
        "test_api": (profile.get("spec_style") or {}).get("dominant_test_api"),
        "scenario_plans": scenario_plans,
        "contains_multi_page_flow": any(bool(x.get("multi_page_flow")) for x in scenario_plans),
        "rules_applied": rule_files,
        "framework_profile_artifact": profile.get("profile_artifact", ""),
        "foundation_change_policy": "proposal_only_without_FRAMEWORK_UPDATE_APPROVED",
        "bdd_runtime": profile.get("cucumber"),
        "cucumber_step_index": cucumber_steps,
        "feature_reuse_index": feature_blueprints,
    }
    safe_name = _key(feature) or "feature"
    out = ARTIFACTS / "generation-plans" / f"{safe_name}-{module or 'auto'}.json"
    write_json(out, plan)
    plan["plan_artifact"] = str(out)
    return plan


def _compact_ranked_candidates(items: list[dict[str, Any]] | None, limit: int = 3) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in list(items or []):
        if not isinstance(item, dict):
            continue
        score = item.get("score")
        # Negative candidates add token cost but do not help reuse decisions.
        if isinstance(score, (int, float)) and score < 0:
            continue
        out.append({k: item.get(k) for k in ("score","file","page_class","name","signature","line","locator_refs","title","step_pattern","source") if item.get(k) not in (None,"",[],{})})
        if len(out) >= limit:
            break
    return out


def _compact_plan_for_codex(plan: dict[str, Any]) -> dict[str, Any]:
    contract = dict(plan.get("framework_contract") or {})
    compact_contract = {k: contract.get(k) for k in (
        "architecture","runner_mode","spec_root","expected_spec_root","page_roots","locator_roots","locator_ownership",
        "fixture_roots","test_data_roots","feature_roots","step_definition_roots","cucumber_config","cucumber_world_roots","cucumber_hook_roots","cucumber_support_roots","module_required","import_style","source_extension"
    ) if contract.get(k) not in (None,"",[],{})}
    scenarios = []
    for scenario in list(plan.get("scenario_plans") or []):
        if not isinstance(scenario, dict):
            continue
        steps = []
        for step in list(scenario.get("steps") or []):
            if not isinstance(step, dict):
                continue
            steps.append({
                k: v for k, v in {
                    "step_index": step.get("step_index"), "action": step.get("action"), "target": step.get("target"),
                    "decision": step.get("decision"), "recommended_page_file": step.get("recommended_page_file"),
                    "reuse_step_definition": step.get("reuse_step_definition"), "reuse_method": step.get("reuse_method"),
                    "reuse_locator": step.get("reuse_locator"),
                    "top_step_definition_candidates": _compact_ranked_candidates(step.get("top_step_definition_candidates")),
                    "top_method_candidates": _compact_ranked_candidates(step.get("top_method_candidates")),
                    "top_locator_candidates": _compact_ranked_candidates(step.get("top_locator_candidates")),
                }.items() if v not in (None,"",[],{})
            })
        analogs = []
        for a in list(scenario.get("analog_spec_candidates") or []):
            if isinstance(a, dict) and (not isinstance(a.get("score"),(int,float)) or a.get("score") >= 0):
                analogs.append({k:a.get(k) for k in ("score","file","titles","imports") if a.get(k) not in (None,"",[],{})})
                if len(analogs) >= 3: break
        scenarios.append({k:v for k,v in {
            "scenario_id": scenario.get("scenario_id"), "title": scenario.get("title"),
            "recommended_page_file": scenario.get("recommended_page_file"), "multi_page_flow": scenario.get("multi_page_flow"),
            "page_files_in_step_plan": scenario.get("page_files_in_step_plan"), "composite_reuse": scenario.get("composite_reuse"),
            "analog_spec_candidates": analogs, "best_analog_spec": scenario.get("best_analog_spec"), "steps": steps
        }.items() if v not in (None,"",[],{})})
    return {k:v for k,v in {
        "framework_path": plan.get("framework_path"), "feature": plan.get("feature"), "module": plan.get("module"),
        "framework_family": plan.get("framework_family"), "framework_flavor": plan.get("framework_flavor"),
        "runner_mode": plan.get("runner_mode"), "generation_naming": plan.get("generation_naming"),
        "framework_contract": compact_contract, "fixture_import": plan.get("fixture_import"), "test_api": plan.get("test_api"),
        "contains_multi_page_flow": plan.get("contains_multi_page_flow"), "scenario_plans": scenarios,
        "runtime": plan.get("runtime"), "browser_grounding_policy": plan.get("browser_grounding_policy"),
        "browser_grounding_evidence": plan.get("browser_grounding_evidence"), "requested_output_mode": plan.get("requested_output_mode"),
        "source_mode": plan.get("source_mode"), "cucumber_generation_contract": plan.get("cucumber_generation_contract"), "foundation_change_policy": plan.get("foundation_change_policy")
    }.items() if v not in (None,"",[],{})}


def _compact_testcases_for_codex(payload: dict[str, Any]) -> dict[str, Any]:
    scenarios = []
    for scenario in list((payload or {}).get("scenarios") or []):
        if not isinstance(scenario, dict):
            continue
        steps = []
        for step in list(scenario.get("steps") or []):
            if isinstance(step, dict):
                steps.append({k:step.get(k) for k in ("step_number","action","target","description","expected","value","value_sensitive","page") if step.get(k) not in (None,"",[],{})})
            elif isinstance(step, str):
                steps.append(step)
        scenarios.append({k:v for k,v in {
            "id": scenario.get("id"), "title": scenario.get("title"), "page": scenario.get("page"),
            "priority": scenario.get("priority"), "preconditions": scenario.get("preconditions"),
            "steps": steps, "expected_result": scenario.get("expected_result"), "test_data": scenario.get("test_data")
        }.items() if v not in (None,"",[],{})})
    return {"feature": payload.get("feature"), "scenario_count": len(scenarios), "scenarios": scenarios}


def architecture_prompt(plan: dict[str, Any], normalized_testcases: dict[str, Any], *, allow_foundation_changes: bool = False) -> str:
    rules = load_rules()
    approval = "FRAMEWORK_UPDATE_APPROVED" if allow_foundation_changes else "NOT APPROVED"
    contract = plan.get('framework_contract') or {}
    runner = str(plan.get('runner_mode') or contract.get('runner_mode') or 'playwright_test')
    flavor = str(plan.get('framework_flavor') or contract.get('architecture') or 'simple')
    requested_output = str(plan.get('requested_output_mode') or 'playwright')
    source_mode = str(plan.get('source_mode') or 'auto')
    page_roots = contract.get('page_roots') or []
    locator_roots = contract.get('locator_roots') or []
    feature_roots = contract.get('feature_roots') or []
    step_roots = contract.get('step_definition_roots') or []
    canonical_test_import = str(plan.get('fixture_import') or '@playwright/test')
    return f"""
You are the AstraHeal adaptive Playwright TypeScript Code Generation Agent running through Codex CLI.

TARGET FRAMEWORK CONTRACT
{json.dumps({
    'framework_path': plan.get('framework_path'),
    'family': plan.get('framework_family'),
    'flavor': flavor,
    'runner_mode': runner,
    'module': plan.get('module'),
    'spec_directory': plan.get('spec_directory'),
    'generation_naming': plan.get('generation_naming'),
    'page_roots': page_roots,
    'locator_roots': locator_roots,
    'locator_ownership': contract.get('locator_ownership'),
    'fixture_roots': contract.get('fixture_roots'),
    'test_data_roots': contract.get('test_data_roots'),
    'feature_roots': feature_roots,
    'step_definition_roots': step_roots,
    'cucumber_config': contract.get('cucumber_config') or {},
    'cucumber_world_roots': contract.get('cucumber_world_roots') or [],
    'cucumber_hook_roots': contract.get('cucumber_hook_roots') or [],
    'requested_output_mode': requested_output,
    'source_mode': source_mode,
    'cucumber_generation_contract': plan.get('cucumber_generation_contract') or {},
}, indent=2)}

HARD RULES (deterministically enforced again after your work)
1. Learn and preserve the target repository architecture. Never convert a discovered framework into AstraHeal's bundled generic layout.
2. The detected framework flavor is {flavor}; runner mode is {runner}. Generate only artifacts compatible with that contract.
2A. USER NAMING CONTRACT: `generation_naming` is authoritative. For Playwright output, create/update exactly the user-named spec in `generation_naming.expected_spec_path`; do NOT name specs from testcase/scenario IDs. Put all normalized scenarios from this input into that one spec by default. For any NEW support file only, derive its basename from `generation_naming.new_page_basename` / `new_locator_basename` while preserving the repository's extension/suffix convention. Existing reusable page/locator files always take precedence and must never be renamed merely to match the spec name.
3. Reuse existing executable specs/features as orchestration blueprints. Reuse page classes, methods, fixtures, data loaders, aliases, locator repositories and shared helpers before creating anything.
4. If flavor=simple and no page layer exists, idiomatic Playwright locators may remain in the spec. Do NOT invent a POM merely because AstraHeal supports POM elsewhere.
5. If a page layer exists, keep specs/step-definitions thin: no direct page.locator/getByRole/getByText/getByTestId/getByLabel/getByPlaceholder when the framework's page/action layer owns UI behavior.
6. If locator_ownership=page_class, place new proven locators in the correct existing page class. If locator_ownership=locator_repository, place locator definitions in the existing locator repository and consume them through the existing page/action class. Never create a second locator architecture.
7. Search for semantically equivalent methods and composite methods first. Preserve multi-page call graphs and returned page-object transitions instead of replaying every low-level testcase step.
8. A missing selector must be grounded by existing framework evidence or the live application. Use the Locator Intelligence priority: explicit test-id -> role+accessible-name -> label -> stable application id -> placeholder -> alt/title -> stable href/custom data attribute -> visible text -> CSS -> XPath last. Reject probable dynamic IDs/generated CSS classes and positional nth selectors when a stable alternative exists. When Playwright MCP is available, use browser_snapshot/browser_find and browser_generate_locator rather than guessing.
9. Preserve the repository's existing fixture/test API, data model, tsconfig aliases/import style, config/environment resolvers and credential loaders. Never hardcode credentials, PINs, tokens, URLs or secrets into generated source.
10. Preserve testcase/Gherkin step order. Never add waitForTimeout as synchronization. Use Playwright auto-waiting, web-first assertions and existing framework helpers.
11. Never modify a .js file when a same-stem .ts source exists. Never modify node_modules, reports, caches, backups, build output or execution artifacts.
12. package.json, lockfiles, playwright.config.*, tsconfig.json, Cucumber config/runtime, BasePage/base fixtures, reporters and global setup/teardown are FOUNDATION files. Current approval: {approval}. If NOT APPROVED, do not retain edits to them; create a minimal proposal under .astraheal/proposals/ instead.
13. Output mode is {requested_output}. For playwright output, generate native Playwright Test specs in the discovered spec directory. For cucumber output, preserve native .feature and step-definition layout when Cucumber is already configured. For both, generate both only when the repository can support both without unapproved foundation changes.
14. In Cucumber mode, Gherkin steps map to unique reusable step definitions; step definitions should call existing page/service methods rather than duplicate selectors when a POM/action layer exists. Preserve the existing World/hooks/state convention.
14A. CUCUMBER LAYOUT FIDELITY: when feature_roots/step_definition_roots are discovered, write only inside those roots. Never create a parallel `features/`, `steps/`, `support/`, `world/` or hooks architecture. `cucumber_generation_contract.expected_feature_path` and its discovered roots are authoritative.
14B. CUCUMBER RUNTIME FIDELITY: preserve the existing Cucumber config file and its paths/require/import/requireModule/loader contract. Do not replace ts-node with tsx, CommonJS with ESM, or vice versa merely because another template uses it.
14C. WORLD/HOOK FIDELITY: if cucumber_world_roots or cucumber_hook_roots already exist, do not create another World or Before/After lifecycle in a step-definition file. Reuse the existing CustomWorld/context/hooks and treat changes to framework-wide World/hooks as foundation changes requiring approval.
14D. STEP-DEFINITION FIDELITY: reuse a semantically equivalent existing Cucumber expression before creating a new one. Never create duplicate/ambiguous expressions. Preserve scenario order and do not invent extra Gherkin scenarios, Examples rows, tags, business data, credentials or assertions unsupported by the normalized source.
15. If Cucumber is requested but the repository has no native runtime/configuration, do not silently install it unless foundation approval was granted. Produce a proposal explaining packages, config, directories and validation commands.
16. If the target uses nested enterprise/module folders, place new artifacts only in the learned module roots. Never default to tests/generated when the repository contract says otherwise.
17. If the framework itself prevents standards-compliant generation, do not silently refactor it. Produce a human proposal naming exact files, reason, minimal change, risk and validation command.
18. Validate using the target runner, not AstraHeal assumptions: Playwright Test -> list generated specs; Cucumber -> dry-run generated features/steps; hybrid -> run the relevant gates. Fix only generation-related discovery/compile errors.
19. Executability is mandatory: after discovery, the exact newly generated testcase must run successfully. If it fails, use the failure plus Playwright MCP/live DOM evidence for a bounded repair; if it still fails, rollback.
20. Runtime metadata under plan.runtime may include BASE_URL, approved named routes and an authenticated storage-state availability flag. These are valid navigation inputs. Never print or persist raw credentials; prefer storage-state or the framework's existing secure credential loader.
21. Every newly introduced locator must be backed by existing framework/DOM evidence or browser-grounding/MCP evidence. Snapshot refs such as e18 are transient interaction handles and MUST NEVER be stored as test locators. Before retaining a new locator, prove count==1 for the intended element, visible==true, enabled/actionable for interactive actions, and then let the generated testcase perform the real interaction. Do not use .first()/.nth() merely to hide ambiguity. Do not create a selector merely because its English name sounds plausible.
22. PLAYWRIGHT TEST IDENTITY: the canonical executable test import for this target is `{canonical_test_import}`. Generated specs must import `test` (and `expect` when appropriate) from exactly that source. Never import executable `test` from `playwright/test` or `playwright`. If the canonical source is a custom fixture, preserve it exactly. Do not mix two test sources in one spec.
23. REAL-AUT FIDELITY GUARD: when a live BASE_URL/AUT is configured, never make an end-to-end testcase pass by replacing the application with generated HTML or broad request fulfillment. Unless the normalized testcase explicitly requests mocking/stubbing, do NOT use page/context.route('**/*') + route.fulfill() to synthesize the AUT, page.setContent(), data:text/html, a local fake page, invented headings/content/routes, or equivalent substitutions. A real application failure must remain a real failure until the actual browser/locator/auth/test-data/application problem is fixed. AstraHeal validates this deterministically after your edits.
24. LOCATOR PROVENANCE GUARD: if live DOM/MCP/browser-grounding evidence proves a stronger compatible semantic locator for the intended element, preserve the highest-ranked approved strategy as primary (testId -> role+accessible name -> label -> stable application id -> placeholder -> alt/title -> stable href/custom attribute -> text). Do not downgrade a proven role/testId/label to generic text/CSS merely because it is shorter. When the framework supports locator fallbacks, secondary fallbacks must also be browser-proven and ordered by stability.
25. SCENARIO FIDELITY GUARD: executable testcase/scenario IDs must exactly correspond to the normalized testcase set. Do not add synthetic business scenarios or silently omit/duplicate requested scenarios. Framework hooks/fixtures are not business scenarios.

REUSE / PLACEMENT PLAN
{json.dumps(_compact_plan_for_codex(plan), indent=2)[:40000]}

NORMALIZED TESTCASES
{json.dumps(_compact_testcases_for_codex(normalized_testcases), indent=2)[:40000]}

RULE CONTRACT SUMMARY
Stable workflow and framework rules are enforced deterministically by AstraHeal after your edits. The hard rules above are the authoritative Codex-facing summary; do not spend time re-reading or reproducing the entire rule YAML unless a repository ambiguity requires it.

Return work only inside the target repository. At the end, print one concise JSON object with changed_files, reused_symbols, created_symbols, proposals, validations, and unresolved_browser_grounding.
""".strip()


def validate_changed_paths(
    framework_path: str | Path,
    changed_files: list[str],
    module: str,
    family: str = "",
    framework_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(framework_path).expanduser().resolve()
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    module_key = module or ""
    contract = framework_contract or {}
    flavor = str(contract.get('architecture') or ('racpad' if family == 'racpad_enterprise_playwright' else ''))
    runner = str(contract.get('runner_mode') or '')
    page_layer = bool(contract.get('page_roots')) or flavor in {'pom', 'layered_pom', 'racpad'}
    expected_spec_root = str(contract.get('spec_root') or '').replace('\\', '/').strip('/')
    page_roots = [str(x).replace('\\', '/').strip('/') for x in (contract.get('page_roots') or [])]
    locator_roots = [str(x).replace('\\', '/').strip('/') for x in (contract.get('locator_roots') or [])]
    feature_roots = [str(x).replace('\\', '/').strip('/') for x in (contract.get('feature_roots') or [])]
    step_roots = [str(x).replace('\\', '/').strip('/') for x in (contract.get('step_definition_roots') or [])]
    world_roots = [str(x).replace('\\', '/').strip('/') for x in (contract.get('cucumber_world_roots') or [])]
    hook_roots = [str(x).replace('\\', '/').strip('/') for x in (contract.get('cucumber_hook_roots') or [])]

    raw_locator_re = re.compile(r"\bpage\.(?:locator|getByRole|getByText|getByTestId|getByLabel|getByPlaceholder|getByAltText|getByTitle)\s*\(")
    for rel in sorted(set(str(x).replace("\\", "/").lstrip("./") for x in changed_files if x)):
        p = root / rel
        parts = [x.lower() for x in Path(rel).parts]
        if any(part in IGNORED_PARTS or part == 'node_modules' for part in parts):
            violations.append({"file": rel, "rule": "forbidden_generated_or_dependency_path"})
        if rel.endswith(".js") and p.with_suffix(".ts").exists():
            violations.append({"file": rel, "rule": "never_modify_js_when_ts_twin_exists"})

        if rel.endswith(('.spec.ts', '.test.ts', '.spec.tsx', '.test.tsx')):
            if expected_spec_root and '<module>' not in expected_spec_root and not (rel == expected_spec_root or rel.startswith(expected_spec_root.rstrip('/') + '/')):
                violations.append({'file': rel, 'rule': 'generated_spec_outside_discovered_test_root', 'expected_prefix': expected_spec_root + '/'})
            if p.exists():
                raw = _read(p, 220_000)
                if page_layer and raw_locator_re.search(raw):
                    violations.append({'file': rel, 'rule': 'raw_locator_in_spec_forbidden_when_page_layer_exists'})
                if 'waitForTimeout(' in raw:
                    violations.append({'file': rel, 'rule': 'hard_wait_forbidden'})

        if rel.endswith('.feature') and feature_roots:
            if not any(rel == base or rel.startswith(base.rstrip('/') + '/') for base in feature_roots):
                violations.append({'file': rel, 'rule': 'feature_outside_discovered_cucumber_root', 'expected_roots': feature_roots})

        filename_looks_like_step = bool(re.search(r'(?:\.steps?|Steps)\.(?:ts|tsx|js|mjs|cjs)$', Path(rel).name))
        in_step_root = any(rel == base or rel.startswith(base.rstrip('/') + '/') for base in step_roots)
        is_step_definition = filename_looks_like_step or in_step_root
        if filename_looks_like_step and step_roots and not in_step_root:
            violations.append({'file': rel, 'rule': 'step_definition_outside_discovered_cucumber_root', 'expected_roots': step_roots})
        if is_step_definition and p.exists():
            raw = _read(p, 220_000)
            if page_layer and raw_locator_re.search(raw):
                violations.append({'file': rel, 'rule': 'raw_locator_in_cucumber_step_forbidden_when_page_layer_exists'})
            if 'waitForTimeout(' in raw:
                violations.append({'file': rel, 'rule': 'hard_wait_forbidden'})
            if (world_roots or hook_roots) and re.search(r'\b(?:setWorldConstructor|Before|After|BeforeAll|AfterAll)\s*\(', raw):
                violations.append({
                    'file': rel, 'rule': 'cucumber_step_must_preserve_existing_world_hooks',
                    'world_roots': world_roots, 'hook_roots': hook_roots,
                    'reason': 'Step definition attempted to create or redefine Cucumber World/hook lifecycle although the framework already owns it.'
                })

        if (any(rel == base or rel.startswith(base.rstrip('/') + '/') for base in world_roots + hook_roots)) and p.exists():
            warnings.append({'file': rel, 'rule': 'cucumber_world_or_hooks_change_requires_human_approval'})

        if p.exists() and rel.endswith(('.ts', '.tsx')) and 'waitForTimeout(' in _read(p, 220_000):
            violations.append({'file': rel, 'rule': 'hard_wait_forbidden'})

        # RACPAD retains extra fixture/module guarantees beyond generic POM checks.
        if family == 'racpad_enterprise_playwright' and rel.endswith('.spec.ts'):
            expected = f"src/test/specs/{module_key}/"
            if module_key and not rel.startswith(expected):
                violations.append({"file": rel, "rule": "racpad_spec_outside_module_project", "expected_prefix": expected})
            if p.exists():
                raw = _read(p, 200_000)
                fixture_prefix = f"@fixtures/{module_key}/" if module_key else "@fixtures/"
                if fixture_prefix not in raw:
                    violations.append({"file": rel, "rule": "racpad_generated_spec_must_reuse_module_fixture", "expected_import_prefix": fixture_prefix})

        if family == 'racpad_enterprise_playwright' and rel.startswith('src/main/pages/shared/'):
            warnings.append({'file': rel, 'rule': 'shared_page_change_requires_human_review'})

        if locator_roots and contract.get('locator_ownership') == 'locator_repository':
            if any(rel.startswith(base.rstrip('/') + '/') for base in page_roots) and p.exists():
                raw = _read(p, 220_000)
                if re.search(r"=\s*(?:this\.)?page\.(?:locator|getByRole|getByText|getByTestId|getByLabel|getByPlaceholder)\s*\(", raw):
                    warnings.append({'file': rel, 'rule': 'layered_pom_locator_should_prefer_existing_locator_repository', 'locator_roots': locator_roots})

        if Path(rel).name in FOUNDATION_NAMES or rel.lower().endswith(('/base.page.ts', '/test-fixture.ts')) or '/reporters/' in rel.lower():
            warnings.append({"file": rel, "rule": "framework_foundation_change_requires_human_approval"})

    # Deterministic Cucumber ambiguity guard: only flag duplicates involving a
    # changed step-definition file so pre-existing framework debt is not rewritten.
    if runner in {'cucumber_js', 'hybrid'} and step_roots:
        index = _cucumber_step_index(root, {'step_definition_roots': step_roots})
        by_expression: dict[str, list[dict[str, Any]]] = {}
        for item in index:
            expr = re.sub(r'\s+', ' ', str(item.get('expression') or '')).strip().casefold()
            if expr:
                by_expression.setdefault(expr, []).append(item)
        changed_norm = {str(x).replace('\\', '/').lstrip('./') for x in changed_files}
        for expr, items in sorted(by_expression.items()):
            files = sorted({str(x.get('file') or '') for x in items})
            if len(items) > 1 and any(f in changed_norm for f in files):
                violations.append({
                    'rule': 'duplicate_cucumber_step_expression',
                    'expression': items[0].get('expression'),
                    'files': files,
                    'reason': 'Generated/modified support code introduces an ambiguous duplicate Cucumber expression; reuse the existing step definition instead.',
                })

    # Deduplicate identical findings caused by overlapping checks.
    def uniq(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set(); out: list[dict[str, Any]] = []
        for item in items:
            key = json.dumps(item, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key); out.append(item)
        return out

    violations = uniq(violations); warnings = uniq(warnings)
    return {
        "ok": not violations,
        "violations": violations,
        "warnings": warnings,
        'framework_family': family,
        'framework_flavor': flavor,
        'runner_mode': runner,
    }

