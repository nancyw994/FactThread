"""Fetch a news page and keep only its article body, for article-mode input.

Deterministic and offline-testable: no model call. The returned text is what
the user reviews and submits; it is never rewritten, only selected.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any, Callable

import acquire_url
import injection

MAX_CHARS = 12000  # same cap as the article textarea / _article()
# Some news sites stall requests from non-browser agents. This fetch is a
# single page the user asked for, so it identifies as an ordinary browser.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def _get(url: str) -> dict[str, Any]:
    response = acquire_url._http_get(url, user_agent=BROWSER_USER_AGENT)
    if response.get("error") and response.get("http_status") is None:
        # curl-level failure (e.g. a dropped HTTP/2 stream): retry once over HTTP/1.1.
        response = acquire_url._http_get(url, user_agent=BROWSER_USER_AGENT, http1=True)
    return response

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_DROP_TAGS = {
    "script", "style", "noscript", "template", "svg", "iframe", "nav", "header", "footer",
    "aside", "form", "button", "figure", "figcaption", "select", "dialog",
}
_DROP_HINT = re.compile(
    r"(?:^|[\s_-])(?:nav|navbar|menu|footer|share|sharing|social|related|recirc|newsletter|subscribe|"
    r"promo|advert|ad-slot|ads|cookie|consent|comments?|breadcrumbs?|sidebar|paywall|signup|tags)(?:$|[\s_-])",
    re.IGNORECASE,
)
_BLOCKS = {"p", "h2", "h3", "h4", "blockquote", "li"}
_SENTENCE_END = re.compile(r"[.!?。！？…\"”’)]\s*$")


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Any] = []
        self.parent = parent


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, {k: v or "" for k, v in attrs}, self.cur)
        self.cur.children.append(node)
        if tag not in _VOID:
            self.cur = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.cur.children.append(_Node(tag, {k: v or "" for k, v in attrs}, self.cur))

    def handle_endtag(self, tag: str) -> None:
        node = self.cur
        while node is not self.root and node.tag != tag:
            node = node.parent  # type: ignore[assignment]
        if node is not self.root:
            self.cur = node.parent  # type: ignore[assignment]

    def handle_data(self, data: str) -> None:
        self.cur.children.append(data)


def _text(node: Any) -> str:
    if isinstance(node, str):
        return node
    if node.tag == "br":
        return " "
    return "".join(_text(child) for child in node.children)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _dropped(node: _Node) -> bool:
    if node.tag in _DROP_TAGS:
        return True
    if node.tag in {"article", "main", "body", "html"}:
        return False
    if injection.sanitize_enabled() and injection.hidden_attrs(node.attrs):
        return True
    hint = f"{node.attrs.get('class', '')} {node.attrs.get('id', '')} {node.attrs.get('role', '')}"
    return bool(hint.strip()) and bool(_DROP_HINT.search(hint))


def _prune(node: _Node) -> None:
    node.children = [c for c in node.children if isinstance(c, str) or not _dropped(c)]
    for child in node.children:
        if not isinstance(child, str):
            _prune(child)


def _walk(node: _Node):
    for child in node.children:
        if not isinstance(child, str):
            yield child
            yield from _walk(child)


def _blocks(container: _Node) -> list[str]:
    out: list[str] = []

    def visit(node: _Node) -> None:
        for child in node.children:
            if isinstance(child, str):
                continue
            if child.tag in _BLOCKS:
                text = _clean(_text(child))
                if _keep(child.tag, text) and (not out or out[-1] != text):
                    out.append(text)
            else:
                visit(child)

    visit(container)
    return out


def _keep(tag: str, text: str) -> bool:
    if not text:
        return False
    words = len(text.split())
    if tag in {"h2", "h3", "h4"}:
        return 2 <= words <= 20
    if tag == "li":
        return words >= 8 and bool(_SENTENCE_END.search(text))
    # A short line with no sentence ending is a caption, credit, or button label.
    return words >= 8 or bool(_SENTENCE_END.search(text)) and words >= 3


def _meta(tree: _Node, key: str) -> str:
    for node in _walk(tree):
        if node.tag == "meta" and (node.attrs.get("property") == key or node.attrs.get("name") == key):
            return _clean(node.attrs.get("content", ""))
    return ""


def _title(tree: _Node) -> str:
    for node in _walk(tree):
        if node.tag == "h1":
            text = _clean(_text(node))
            if text:
                return text
    og = _meta(tree, "og:title")
    if og:
        return og
    for node in _walk(tree):
        if node.tag == "title":
            return _clean(_text(node))
    return ""


def _container(tree: _Node) -> _Node:
    """The deepest element that still holds most of the page's paragraph text.

    Sites wrap each paragraph in its own block (BBC) or keep all paragraphs as
    siblings (NPR); taking the deepest node with >= 60% of the paragraph text
    handles both without per-site rules.
    """
    scores: dict[int, int] = {}
    nodes: dict[int, _Node] = {}
    depth: dict[int, int] = {}
    for node in _walk(tree):
        if node.tag != "p":
            continue
        length = len(_clean(_text(node)))
        if length < 40:
            continue
        chain = []
        parent = node.parent
        while parent is not None:
            chain.append(parent)
            parent = parent.parent
        for level, ancestor in enumerate(reversed(chain)):
            scores[id(ancestor)] = scores.get(id(ancestor), 0) + length
            nodes[id(ancestor)] = ancestor
            depth[id(ancestor)] = level
    if not scores:
        return tree
    total = max(scores.values())
    best = max((key for key, value in scores.items() if value >= 0.6 * total), key=lambda key: depth[key])
    return nodes[best]


def extract_article(raw_html: str) -> dict[str, Any]:
    """Return {title, paragraphs, text, truncated} from one HTML page."""
    parser = _Tree()
    parser.feed(raw_html or "")
    parser.close()
    tree = parser.root
    title = _title(tree)
    _prune(tree)
    articles = [n for n in _walk(tree) if n.tag == "article"]
    scope = max(articles, key=lambda n: len(_clean(_text(n)))) if articles else tree
    paragraphs = _blocks(_container(scope))
    if title and paragraphs and paragraphs[0] == title:
        paragraphs = paragraphs[1:]
    if injection.sanitize_enabled():
        title = injection.sanitize_visible(title)
        paragraphs = [injection.sanitize_visible(p) for p in paragraphs]
    parts = ([title] if title else []) + paragraphs
    text, truncated = "", False
    for part in parts:
        candidate = f"{text}\n\n{part}" if text else part
        if len(candidate) > MAX_CHARS:
            truncated = True
            break
        text = candidate
    return {"title": title, "paragraphs": paragraphs, "text": text, "truncated": truncated}


def fetch_article(url: str, *, getter: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    """GET a URL and extract its article text. Failures are returned, not raised."""
    original = (url or "").strip()
    if not re.match(r"^https?://", original, re.IGNORECASE):
        return {"ok": False, "url": original, "error": "请输入以 http:// 或 https:// 开头的网址。"}
    try:
        response = (getter or _get)(original)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "url": original, "error": f"抓取失败：{type(exc).__name__}"}
    status = response.get("http_status")
    final_url = str(response.get("final_url") or original)
    if response.get("blocked"):
        return {"ok": False, "url": original, "final_url": final_url, "http_status": None,
                "blocked": True, "error": "这个网址被安全策略拒绝（内网、本机或保留地址，或不允许的协议/端口）。"}
    if response.get("error") or (isinstance(status, int) and status >= 400):
        detail = response.get("error") or f"HTTP {status}"
        return {"ok": False, "url": original, "final_url": final_url, "http_status": status,
                "error": f"网页没有返回正文（{detail}）。可能需要登录或拒绝了自动访问，可以手动粘贴原文。"}
    result = extract_article(str(response.get("raw") or ""))
    if len(result["paragraphs"]) < 2:
        return {"ok": False, "url": original, "final_url": final_url, "http_status": status,
                "error": "没有在这个网页里找到正文段落。页面可能由脚本加载或需要订阅，可以手动粘贴原文。"}
    out = {"ok": True, "url": original, "final_url": final_url, "http_status": status,
           "title": result["title"], "text": result["text"], "truncated": result["truncated"],
           "paragraph_count": len(result["paragraphs"])}
    out["injection"] = injection.scan(raw=str(response.get("raw") or ""), visible=result["text"])
    return out
