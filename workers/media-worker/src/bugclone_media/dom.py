"""Masked DOM snapshots (capture extension ``dom-snapshot-N.html``) as element lists (FP-09).

The snapshot is parsed with the standard library HTML tokenizer: nothing is executed, no external
resource is fetched, scripts/styles are skipped. Each element keeps a stable selector (test id first,
then ``#id``, then a short ``nth-of-type`` path), its role/label, its visible text (redacted with
``bugclone_privacy`` and bounded) and the 1-based source line, which becomes the evidence locator.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from html.parser import HTMLParser
from pathlib import Path

from pydantic import BaseModel, Field

from bugclone_privacy import redact_text

MAX_DOM_BYTES = 4 * 1024 * 1024
MAX_ELEMENTS = 20_000
MAX_TEXT = 500
MAX_DEPTH = 256
TESTID_ATTRS = ("data-testid", "data-test", "data-qa", "data-cy")
_SKIP_CONTENT = frozenset({"script", "style", "template", "noscript", "head", "title"})
_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)
_SAFE_ATTR_VALUE = re.compile(r"^[A-Za-z0-9_\-.:]{1,120}$")
_SPACE = re.compile(r"\s+")


class DomElement(BaseModel):
    """One element of a DOM snapshot. ``line`` is the 1-based line of its start tag."""

    index: int
    tag: str
    selector: str
    path: str
    line: int = Field(ge=1)
    testid: str | None = None
    element_id: str | None = None
    role: str | None = None
    label: str | None = None
    text_sanitized: str = ""
    own_text: bool = False
    depth: int = 0


class _Node:
    __slots__ = ("attrs", "children", "depth", "index", "line", "own", "parent", "tag", "texts", "type_index")

    def __init__(self, tag: str, attrs: dict[str, str], line: int, parent: _Node | None, index: int) -> None:
        self.tag = tag
        self.attrs = attrs
        self.line = line
        self.parent = parent
        self.index = index
        self.children: list[_Node] = []
        self.texts: list[str] = []
        self.own = False
        self.depth: int = 0 if parent is None else parent.depth + 1
        self.type_index = 1


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[_Node] = []
        self.stack: list[_Node] = []
        self.skip_depth = 0
        self.truncated = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.skip_depth:
            if tag not in _VOID:
                self.skip_depth += 1
            return
        if tag in _SKIP_CONTENT:
            if tag not in _VOID:
                self.skip_depth = 1
            return
        if len(self.nodes) >= MAX_ELEMENTS or len(self.stack) >= MAX_DEPTH:
            self.truncated = True
            return
        parent = self.stack[-1] if self.stack else None
        node = _Node(tag, {k.lower(): (v or "") for k, v in attrs}, self.getpos()[0], parent, len(self.nodes))
        if parent is not None:
            node.type_index = 1 + sum(1 for c in parent.children if c.tag == tag)
            parent.children.append(node)
        self.nodes.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID and self.stack and self.stack[-1].tag == tag.lower() and not self.skip_depth:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.skip_depth:
            if tag not in _VOID:
                self.skip_depth -= 1
            return
        for position in range(len(self.stack) - 1, -1, -1):
            if self.stack[position].tag == tag:
                del self.stack[position:]
                return

    def handle_data(self, data: str) -> None:
        if self.skip_depth or not self.stack:
            return
        text = data.strip()
        if not text:
            return
        node = self.stack[-1]
        node.own = True
        for owner in (node, *self._ancestors(node)):
            if sum(len(t) for t in owner.texts) < MAX_TEXT * 2:
                owner.texts.append(text)

    @staticmethod
    def _ancestors(node: _Node) -> Iterable[_Node]:
        current = node.parent
        while current is not None:
            yield current
            current = current.parent


def _attr_selector(name: str, value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'[{name}="{escaped}"]'


def _path(node: _Node) -> str:
    parts: list[str] = []
    current: _Node | None = node
    while current is not None and current.tag not in ("html",):
        parts.append(f"{current.tag}:nth-of-type({current.type_index})")
        current = current.parent
        if len(parts) >= 12:
            break
    return " > ".join(reversed(parts))


def _selector(node: _Node) -> tuple[str, str | None, str | None]:
    for attr in TESTID_ATTRS:
        value = node.attrs.get(attr, "").strip()
        if value and _SAFE_ATTR_VALUE.match(value):
            return _attr_selector(attr, value), value, None
    element_id = node.attrs.get("id", "").strip()
    if element_id and _SAFE_ATTR_VALUE.match(element_id) and not re.search(r"\d{4,}|^:r", element_id):
        return f"#{element_id}", None, element_id
    return _path(node), None, None


def normalize_text(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


def parse_dom_snapshot(
    path: Path,
    *,
    max_bytes: int = MAX_DOM_BYTES,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
) -> tuple[list[DomElement], bool]:
    """Elements of a masked HTML snapshot and whether parsing was truncated (size, element or depth cap)."""
    raw = Path(path).read_bytes()
    truncated = len(raw) > max_bytes
    html = raw[:max_bytes].decode("utf-8", "replace")
    parser = _Parser()
    parser.feed(html)
    parser.close()
    canaries = tuple(canaries)
    sensitive_values = tuple(sensitive_values)
    elements: list[DomElement] = []
    for node in parser.nodes:
        if node.tag in ("html", "body"):
            continue
        selector, testid, element_id = _selector(node)
        text = normalize_text(" ".join(node.texts))[: MAX_TEXT * 2]
        label = node.attrs.get("aria-label") or node.attrs.get("title") or node.attrs.get("alt") or None
        elements.append(
            DomElement(
                index=len(elements),
                tag=node.tag,
                selector=selector,
                path=_path(node),
                line=max(1, node.line),
                testid=testid,
                element_id=element_id,
                role=(node.attrs.get("role") or None),
                label=redact_text(label, canaries=canaries, sensitive_values=sensitive_values)[:200] if label else None,
                text_sanitized=redact_text(text, canaries=canaries, sensitive_values=sensitive_values)[:MAX_TEXT],
                own_text=node.own,
                depth=node.depth,
            )
        )
    return elements, truncated or parser.truncated


_SELECTOR_RE = re.compile(
    r"^\s*(?:"
    r"\[(?P<attr>[a-z][a-z0-9_-]{0,40})\s*=\s*(?P<q>[\"']?)(?P<value>[^\"'\]]{1,120})(?P=q)\]"
    r"|#(?P<id>[A-Za-z0-9_\-.:]{1,120})"
    r"|(?P<tag>[a-z][a-z0-9-]{0,20})"
    r")\s*$"
)


def select_elements(elements: Iterable[DomElement], selector: str) -> list[DomElement]:
    """Elements matching a simple selector: ``[data-testid="x"]`` (any attribute among test ids,
    ``role``, ``aria-label``), ``#id`` or a tag name, or an exact selector/path produced by this module."""
    items = list(elements)
    exact = [e for e in items if selector in (e.selector, e.path)]
    if exact:
        return exact
    match = _SELECTOR_RE.match(selector)
    if match is None:
        raise ValueError('unsupported selector: use [data-testid="..."], #id, a tag name or a returned selector')
    if match.group("attr"):
        attr, value = match.group("attr"), match.group("value")
        if attr in TESTID_ATTRS:
            return [e for e in items if e.testid == value]
        if attr == "role":
            return [e for e in items if e.role == value]
        if attr == "aria-label":
            return [e for e in items if e.label == value]
        if attr == "id":
            return [e for e in items if e.element_id == value]
        raise ValueError(f"attribute {attr!r} is not indexed; use a test id, role, aria-label or id")
    if match.group("id"):
        return [e for e in items if e.element_id == match.group("id")]
    return [e for e in items if e.tag == match.group("tag")]
