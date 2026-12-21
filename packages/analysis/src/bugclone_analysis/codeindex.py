# SPDX-License-Identifier: Apache-2.0
"""Read-only source index (FR-20, FP-16): files + hashes, symbols, HTTP routes, search, and
verification of ``file:line@commit`` references.

Pure Python: Python files are parsed with :mod:`ast`; JavaScript/TypeScript symbols and routes use
line-oriented regular expressions. Route extraction covers FastAPI/Starlette/Flask decorators,
Django ``urls.py`` (``path``/``re_path``), Express (``app.get``/``router.post``...) and NestJS
(``@Controller`` + ``@Get``...). Nothing in the snapshot is imported or executed. Secret-bearing
files (``.env*``, keys) and symlinks are never indexed.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from bugclone_domain.models.evidence import CodeReference

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "dist",
        "build",
        ".next",
        "target",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "coverage",
        ".idea",
        ".vscode",
        ".bugclone",
    }
)
TEXT_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".mjs",
        ".cjs",
        ".jsx",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".vue",
        ".svelte",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".sql",
        ".html",
        ".htm",
        ".jinja",
        ".jinja2",
        ".j2",
        ".md",
        ".txt",
        ".cfg",
        ".ini",
        ".css",
        ".graphql",
        ".proto",
        ".rb",
        ".go",
        ".java",
        ".kt",
        ".cs",
        ".php",
        ".rs",
    }
)
SECRET_FILE_RE = re.compile(r"(^\.env(\..*)?$|\.pem$|\.key$|\.p12$|\.pfx$|^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$)", re.I)
LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
}
HTTP_VERBS = ("get", "post", "put", "patch", "delete", "head", "options")

_JS_FUNCTION_RE = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?"
    r"(?:function\b|\([^)]*\)\s*(?::\s*[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)"
)
_JS_CLASS_RE = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
_JS_METHOD_RE = re.compile(
    r"^\s+(?:(?:public|private|protected|static|async|readonly|override)\s+)*([A-Za-z_$][\w$]*)\s*\(.*\)\s*"
    r"(?::\s*[^{]+)?\{\s*$"
)
_JS_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "function", "return", "constructor", "else", "do"})
_EXPRESS_RE = re.compile(
    r"\b([A-Za-z_$][\w$]*)\s*\.\s*(get|post|put|patch|delete|head|options|all)\s*\(\s*(['\"`])([^'\"`]+)\3"
)
_NEST_CONTROLLER_RE = re.compile(r"@Controller\s*\(\s*(?:(['\"`])([^'\"`]*)\1|\{[^}]*path\s*:\s*(['\"`])([^'\"`]*)\3)?")
_NEST_ROUTE_RE = re.compile(r"@(Get|Post|Put|Patch|Delete|Head|Options|All)\s*\(\s*(?:(['\"`])([^'\"`]*)\2)?\s*\)")
_PY_TRACE_RE = re.compile(r'File "(?P<path>[^"]+)", line (?P<line>\d+)')
_JS_TRACE_RE = re.compile(r"\(?(?P<path>[^\s()]+?\.(?:[cm]?[jt]sx?)):(?P<line>\d+)(?::\d+)?\)?")
_PARAM_TOKEN_RE = re.compile(r"\{[^}/]+\}|:[A-Za-z_][\w]*|<(?:[a-z]+:)?[A-Za-z_][\w]*>")


def normalize_route(path: str) -> str:
    """``/orders/{id}`` == ``/orders/:id`` == ``orders/<int:pk>/`` -> ``/orders/{}``."""
    path = re.sub(r"\(\?P<[^>]+>[^)]*\)", "{}", path.strip())  # Django re_path named groups
    path = "/" + path.replace("^", "").replace("$", "").strip("/")
    path = _PARAM_TOKEN_RE.sub("{}", path)
    return re.sub(r"/+", "/", path).rstrip("/") or "/"


def _join_route(prefix: str, sub: str) -> str:
    joined = "/".join(p.strip("/") for p in (prefix, sub) if p and p.strip("/"))
    return "/" + joined


@dataclass(frozen=True, slots=True)
class Symbol:
    name: str
    qualname: str
    kind: str
    path: str
    line: int
    end_line: int | None
    language: str


@dataclass(frozen=True, slots=True)
class Route:
    method: str
    path: str
    framework: str
    handler: str | None
    file: str
    line: int

    @property
    def normalized(self) -> str:
        return normalize_route(self.path)


@dataclass(slots=True)
class FileEntry:
    path: str
    sha256: str
    size: int
    language: str
    lines: list[str]
    mtime_ns: int


@dataclass(slots=True)
class CodeIndex:
    """Readonly index of one source snapshot at one commit."""

    root: Path
    commit: str | None
    files: dict[str, FileEntry] = field(default_factory=dict)
    symbols: list[Symbol] = field(default_factory=list)
    routes: list[Route] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    truncated: bool = False
    max_files: int = 20_000
    max_file_bytes: int = 1_048_576
    max_total_bytes: int = 64 * 1_048_576

    # ------------------------------------------------------------------ build / refresh
    @classmethod
    def build(
        cls,
        root: Path,
        commit: str | None = None,
        *,
        max_files: int = 20_000,
        max_file_bytes: int = 1_048_576,
        max_total_bytes: int = 64 * 1_048_576,
    ) -> CodeIndex:
        index = cls(
            root=Path(root).resolve(),
            commit=commit,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
        if not index.root.is_dir():
            raise FileNotFoundError("source snapshot directory does not exist")
        total = 0
        candidates, index.skipped = index._walk()
        for rel, abs_path in candidates:
            entry = index._load(rel, abs_path)
            if entry is None:
                continue
            if len(index.files) >= max_files or total + entry.size > max_total_bytes:
                index.truncated = True
                break
            total += entry.size
            index.files[rel] = entry
        index._reindex_all()
        return index

    def refresh(self) -> list[str]:
        """Incremental update: re-read changed/added files, drop removed ones. Returns changed paths."""
        seen: set[str] = set()
        changed: list[str] = []
        candidates, self.skipped = self._walk()
        for rel, abs_path in candidates:
            seen.add(rel)
            current = self.files.get(rel)
            try:
                stat = abs_path.stat()
            except OSError:
                continue
            if current is not None and current.mtime_ns == stat.st_mtime_ns and current.size == stat.st_size:
                continue
            entry = self._load(rel, abs_path)
            if entry is None:
                continue
            if current is None or current.sha256 != entry.sha256:
                changed.append(rel)
            self.files[rel] = entry
        for rel in [r for r in self.files if r not in seen]:
            del self.files[rel]
            changed.append(rel)
        if changed:
            self._reindex_all()
        return sorted(changed)

    def _walk(self) -> tuple[list[tuple[str, Path]], list[str]]:
        out: list[tuple[str, Path]] = []
        skipped: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not Path(dirpath, d).is_symlink())
            for name in sorted(filenames):
                abs_path = Path(dirpath, name)
                rel = abs_path.relative_to(self.root).as_posix()
                if abs_path.is_symlink() or SECRET_FILE_RE.search(name):
                    skipped.append(rel)
                    continue
                if abs_path.suffix.lower() not in TEXT_EXTENSIONS:
                    continue
                if abs_path.stat().st_size > self.max_file_bytes:
                    skipped.append(rel)
                    continue
                out.append((rel, abs_path))
        return out, skipped

    def _load(self, rel: str, abs_path: Path) -> FileEntry | None:
        try:
            stat = abs_path.stat()
            if stat.st_size > self.max_file_bytes:
                return None
            raw = abs_path.read_bytes()
        except OSError:
            return None
        if b"\x00" in raw[:8192]:
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
        return FileEntry(
            path=rel,
            sha256=hashlib.sha256(raw).hexdigest(),
            size=len(raw),
            language=LANGUAGES.get(abs_path.suffix.lower(), "text"),
            lines=text.splitlines(),
            mtime_ns=stat.st_mtime_ns,
        )

    def _reindex_all(self) -> None:
        self.symbols = []
        self.routes = []
        for entry in self.files.values():
            if entry.language == "python":
                self._index_python(entry)
            elif entry.language in ("javascript", "typescript"):
                self._index_js(entry)

    # ------------------------------------------------------------------ python
    def _index_python(self, entry: FileEntry) -> None:
        source = "\n".join(entry.lines)
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            return
        prefixes: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                func = node.value.func
                func_name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if func_name in ("APIRouter", "Blueprint", "Router"):
                    prefix = next(
                        (
                            kw.value.value
                            for kw in node.value.keywords
                            if kw.arg in ("prefix", "url_prefix")
                            and isinstance(kw.value, ast.Constant)
                            and isinstance(kw.value.value, str)
                        ),
                        "",
                    )
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            prefixes[target.id] = prefix
        self._walk_python(entry, tree.body, [], prefixes)
        if PurePosixPath(entry.path).name == "urls.py":
            self._django_routes(entry, tree)

    def _walk_python(self, entry: FileEntry, body: list[ast.stmt], stack: list[str], prefixes: dict[str, str]) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                qual = ".".join([*stack, node.name])
                kind = "class" if isinstance(node, ast.ClassDef) else ("method" if stack else "function")
                self.symbols.append(
                    Symbol(node.name, qual, kind, entry.path, node.lineno, getattr(node, "end_lineno", None), "python")
                )
                if not isinstance(node, ast.ClassDef):
                    self._python_routes(entry, node, qual, prefixes)
                self._walk_python(entry, node.body, [*stack, node.name], prefixes)

    def _python_routes(
        self, entry: FileEntry, node: ast.FunctionDef | ast.AsyncFunctionDef, qual: str, prefixes: dict[str, str]
    ) -> None:
        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call) or not isinstance(deco.func, ast.Attribute):
                continue
            attr = deco.func.attr.lower()
            owner = deco.func.value.id if isinstance(deco.func.value, ast.Name) else ""
            path_arg = deco.args[0] if deco.args else next((k.value for k in deco.keywords if k.arg == "path"), None)
            if not (isinstance(path_arg, ast.Constant) and isinstance(path_arg.value, str)):
                continue
            prefix = prefixes.get(owner, "")
            methods: list[str] = []
            framework = "fastapi"
            if attr in HTTP_VERBS:
                methods = [attr.upper()]
            elif attr in ("route", "api_route", "add_api_route"):
                framework = "flask" if attr == "route" else "fastapi"
                for kw in deco.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, ast.List | ast.Tuple):
                        methods = [
                            str(e.value).upper()
                            for e in kw.value.elts
                            if isinstance(e, ast.Constant) and isinstance(e.value, str)
                        ]
                methods = methods or ["GET"]
            else:
                continue
            for method in methods:
                self.routes.append(
                    Route(method, _join_route(prefix, path_arg.value), framework, qual, entry.path, node.lineno)
                )

    def _django_routes(self, entry: FileEntry, tree: ast.Module) -> None:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name not in ("path", "re_path", "url") or len(node.args) < 2:
                continue
            first = node.args[0]
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            handler = ast.unparse(node.args[1])[:120]
            self.routes.append(Route("ANY", _join_route("", first.value), "django", handler, entry.path, node.lineno))

    # ------------------------------------------------------------------ javascript / typescript
    def _index_js(self, entry: FileEntry) -> None:
        class_stack: list[tuple[str, int]] = []
        depth = 0
        controller_prefix: str | None = None
        pending_routes: list[tuple[str, str, int]] = []
        for number, line in enumerate(entry.lines, start=1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue
            while class_stack and depth < class_stack[-1][1]:
                class_stack.pop()
            matched_symbol = False
            for regex, kind in ((_JS_CLASS_RE, "class"), (_JS_FUNCTION_RE, "function"), (_JS_ARROW_RE, "function")):
                m = regex.match(line)
                if m:
                    qual = ".".join([*(c for c, _ in class_stack), m.group(1)]) if kind != "class" else m.group(1)
                    self.symbols.append(Symbol(m.group(1), qual, kind, entry.path, number, None, entry.language))
                    if kind == "class":
                        class_stack.append((m.group(1), depth + 1))
                    matched_symbol = True
                    break
            if not matched_symbol and class_stack:
                m = _JS_METHOD_RE.match(line)
                if m and m.group(1) not in _JS_KEYWORDS:
                    qual = f"{class_stack[-1][0]}.{m.group(1)}"
                    self.symbols.append(Symbol(m.group(1), qual, "method", entry.path, number, None, entry.language))
                    for verb, sub, deco_line in pending_routes:
                        self.routes.append(
                            Route(
                                verb, _join_route(controller_prefix or "", sub), "nestjs", qual, entry.path, deco_line
                            )
                        )
                    pending_routes = []
            for m in _EXPRESS_RE.finditer(line):
                owner, verb, _, path = m.groups()
                if path.startswith("/") and owner not in ("axios", "fetch", "request", "http", "client", "supertest"):
                    method = "ANY" if verb == "all" else verb.upper()
                    self.routes.append(Route(method, path, "express", None, entry.path, number))
            c = _NEST_CONTROLLER_RE.search(line)
            if c:
                controller_prefix = c.group(2) or c.group(4) or ""
            r = _NEST_ROUTE_RE.search(line)
            if r:
                verb = r.group(1).upper()
                pending_routes.append(("ANY" if verb == "ALL" else verb, r.group(3) or "", number))
            depth += line.count("{") - line.count("}")

    # ------------------------------------------------------------------ queries
    def _safe_rel(self, path: str) -> str | None:
        candidate = path.replace("\\", "/").strip()
        root_posix = self.root.as_posix().rstrip("/") + "/"
        if candidate.startswith(root_posix):
            candidate = candidate[len(root_posix) :]
        while candidate.startswith("./"):
            candidate = candidate[2:]
        pure = PurePosixPath(candidate)
        if not candidate or pure.is_absolute() or ".." in pure.parts or re.match(r"^[A-Za-z]:", candidate):
            return None
        return pure.as_posix()

    def line_text(self, path: str, line: int) -> str | None:
        rel = self._safe_rel(path)
        entry = self.files.get(rel) if rel else None
        if entry is None or not 1 <= line <= len(entry.lines):
            return None
        return entry.lines[line - 1]

    def line_hash(self, path: str, line: int) -> str | None:
        text = self.line_text(path, line)
        return None if text is None else "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()

    def enclosing_symbol(self, path: str, line: int) -> Symbol | None:
        best: Symbol | None = None
        for symbol in self.symbols:
            if symbol.path != path or symbol.line > line:
                continue
            if symbol.end_line is not None and symbol.end_line < line:
                continue
            if best is None or symbol.line >= best.line:
                best = symbol
        return best

    def anchor(self, path: str, line: int) -> CodeReference | None:
        """A verified reference for an existing line (excerpt + enclosing symbol)."""
        rel = self._safe_rel(path)
        text = self.line_text(path, line) if rel else None
        if rel is None or text is None:
            return None
        symbol = self.enclosing_symbol(rel, line)
        return CodeReference(
            path=rel,
            line=line,
            commit=self.commit,
            symbol=symbol.qualname if symbol else None,
            excerpt=text.strip()[:400] or None,
            verified=True,
        )

    def verify(self, ref: CodeReference) -> CodeReference:
        """Check that ``ref`` points at an existing file/line (and excerpt/hash) at this commit."""
        failed = ref.model_copy(update={"verified": False})
        rel = self._safe_rel(ref.path)
        if rel is None:
            return failed
        if (
            ref.commit
            and self.commit
            and not (self.commit.startswith(ref.commit) or ref.commit.startswith(self.commit))
        ):
            return failed
        text = self.line_text(rel, ref.line)
        if text is None:
            return failed
        if ref.excerpt:
            claimed = ref.excerpt.strip()
            if claimed.startswith("sha256:"):
                if claimed != self.line_hash(rel, ref.line):
                    return failed
            elif _squash(claimed) not in _squash(text) or not _squash(claimed):
                return failed
        anchored = self.anchor(rel, ref.line)
        assert anchored is not None
        return anchored.model_copy(update={"symbol": ref.symbol or anchored.symbol})

    def find_routes(self, method: str | None, path: str) -> list[Route]:
        """Routes serving ``method path``. Express sub-routers are mounted elsewhere, so an unprefixed
        Express route also matches as a path suffix (weaker match, listed after exact ones)."""
        target = normalize_route(path)
        exact: list[Route] = []
        suffix: list[Route] = []
        for route in self.routes:
            if method and route.method not in (method.upper(), "ANY"):
                continue
            if route.normalized == target:
                exact.append(route)
            elif route.framework == "express" and route.normalized != "/" and target.endswith(route.normalized):
                suffix.append(route)
        return exact + suffix

    def route_reference(self, route: Route) -> CodeReference | None:
        """Anchor of the route declaration; the symbol is the handler when it is known."""
        ref = self.anchor(route.file, route.line)
        if ref is not None and route.handler and route.framework != "django":
            ref = ref.model_copy(update={"symbol": route.handler})
        return ref

    def search(self, query: str, *, limit: int = 50) -> list[CodeReference]:
        """Routes, then symbols, then text lines matching ``query`` (case-insensitive)."""
        query = query.strip()
        if not query:
            return []
        results: list[CodeReference] = []
        seen: set[tuple[str, int]] = set()

        def add(path: str, line: int, ref: CodeReference | None = None) -> None:
            if (path, line) in seen or len(results) >= limit:
                return
            ref = ref or self.anchor(path, line)
            if ref is not None:
                seen.add((path, line))
                results.append(ref)

        route_query = re.match(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)?\s*(/\S*)$", query, re.IGNORECASE)
        if route_query:
            for route in self.find_routes(route_query.group(1), route_query.group(2)):
                add(route.file, route.line, self.route_reference(route))
        lowered = query.lower()
        ranked = sorted(
            (s for s in self.symbols if lowered in s.name.lower() or lowered == s.qualname.lower()),
            key=lambda s: (s.name.lower() != lowered, not s.name.lower().startswith(lowered), s.path, s.line),
        )
        for symbol in ranked:
            add(symbol.path, symbol.line)
        for entry in self.files.values():
            if len(results) >= limit:
                break
            for number, line in enumerate(entry.lines, start=1):
                if lowered in line.lower():
                    add(entry.path, number)
                    if len(results) >= limit:
                        break
        return results

    def snippet(self, path: str, line: int, *, context: int = 40) -> tuple[int, list[str], bool] | None:
        """``(start_line, lines, reaches_eof)`` around ``line``; whole file when it is short."""
        rel = self._safe_rel(path)
        entry = self.files.get(rel) if rel else None
        if entry is None:
            return None
        if len(entry.lines) <= 2 * context + 1:
            return 1, list(entry.lines), True
        start = max(1, line - context)
        end = min(len(entry.lines), line + context)
        return start, entry.lines[start - 1 : end], end == len(entry.lines)

    def resolve_stack_frame(self, frame: str) -> CodeReference | None:
        """Map a Python or JS stack frame (``File "app/x.py", line 3`` / ``at f (src/x.ts:10:5)``)."""
        for regex in (_PY_TRACE_RE, _JS_TRACE_RE):
            m = regex.search(frame)
            if not m:
                continue
            raw_path = m.group("path").replace("\\", "/")
            line = int(m.group("line"))
            candidates = [p for p in self.files if raw_path == p or raw_path.endswith("/" + p) or p.endswith(raw_path)]
            if len(candidates) == 1:
                return self.anchor(candidates[0], line)
        return None

    def file_sha256(self, path: str) -> str | None:
        rel = self._safe_rel(path)
        entry = self.files.get(rel) if rel else None
        return entry.sha256 if entry else None

    def absolute_path(self, path: str) -> Path | None:
        """Absolute path of an indexed file (never outside the snapshot root)."""
        rel = self._safe_rel(path)
        if rel is None or rel not in self.files:
            return None
        return self.root / rel


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()
