"""The console's Docs pages: the repository's docs/ folder (mounted read-only at DOCS_DIR).

Markdown documents are rendered inside the console layout; the "How VIPCON works" page is a complete
HTML document of its own and is served as it is, with a content security policy that allows only its
own inline script (by hash) and Google Fonts. The files come from the repository, not from users.
"""

import base64
import hashlib
import os
import re

from config import env

DOCS_DIR = env("DOCS_DIR", "/docs")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

# Order and notes for the documents we know; anything else in docs/ is listed after them.
KNOWN = {
    "how-vipcon-works": {"order": 0, "audience": "Clients and teams", "file": "diagrams/index.html",
                         "title": "How VIPCON works",
                         "summary": "Architecture diagrams, security layers, updates, monitoring, and 20 questions and answers. The same page can be shared with clients."},
    "device-onboarding": {"order": 1, "audience": "Technicians and support"},
    "design-internet-access": {"order": 2, "audience": "Engineering"},
    "plan-v2": {"order": 3, "audience": "Internal · Bahasa Indonesia"},
}


def _first(pattern, text, default=""):
    m = re.search(pattern, text, re.M)
    return m.group(1).strip() if m else default


def _summary(text):
    """The first paragraph after the title, as plain text."""
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if block and not block.startswith(("#", "|", "-", "*", ">", "```", "<")):
            plain = re.sub(r"[`*_\[\]]|\(http[^)]*\)", "", " ".join(block.split()))
            return plain[:220] + ("…" if len(plain) > 220 else "")
    return ""


def list_docs():
    """[{slug, title, summary, audience, kind}] for every document in DOCS_DIR."""
    out = []
    if not os.path.isdir(DOCS_DIR):
        return out
    for name in sorted(os.listdir(DOCS_DIR)):
        if not name.endswith(".md"):
            continue
        slug = name[:-3]
        if not SLUG_RE.match(slug):
            continue
        with open(os.path.join(DOCS_DIR, name), encoding="utf-8") as f:
            text = f.read()
        meta = KNOWN.get(slug, {})
        out.append({"slug": slug, "kind": "markdown", "title": _first(r"^#\s+(.+)$", text, slug),
                    "summary": _summary(text), "audience": meta.get("audience", ""), "order": meta.get("order", 50)})
    for slug, meta in KNOWN.items():
        if meta.get("file") and os.path.isfile(os.path.join(DOCS_DIR, meta["file"])):
            out.append({"slug": slug, "kind": "page", "title": meta["title"], "summary": meta["summary"],
                        "audience": meta["audience"], "order": meta["order"]})
    return sorted(out, key=lambda d: (d["order"], d["title"]))


def find(slug):
    if not SLUG_RE.match(slug or ""):
        return None
    return next((d for d in list_docs() if d["slug"] == slug), None)


def render_markdown(slug):
    """(title, html, headings) for docs/<slug>.md."""
    import markdown

    with open(os.path.join(DOCS_DIR, slug + ".md"), encoding="utf-8") as f:
        text = f.read()
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc", "sane_lists"],
                           extension_configs={"toc": {"permalink": False, "toc_depth": "2"}})
    html = md.convert(text)
    headings = []
    for top in md.toc_tokens:  # h1 at the top, its h2 children underneath
        for t in ([top] if top["level"] == 2 else top.get("children", [])):
            if t["level"] == 2:
                headings.append((t["id"], t["name"]))
    title = _first(r"^#\s+(.+)$", text, slug)
    # The first <h1> is the page title in the console's header.
    html = re.sub(r"^\s*<h1[^>]*>.*?</h1>", "", html, count=1, flags=re.S)
    return title, html, headings


def page(slug):
    """(html, content-security-policy) for a standalone HTML document."""
    meta = KNOWN[slug]
    with open(os.path.join(DOCS_DIR, meta["file"]), encoding="utf-8") as f:
        html = f.read()
    hashes = []
    for body in re.findall(r"<script>(.*?)</script>", html, re.S):
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        hashes.append(f"'sha256-{digest}'")
    csp = ("default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline' https://fonts.googleapis.com; "
           "font-src https://fonts.gstatic.com; script-src " + (" ".join(hashes) or "'none'") +
           "; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    return html, csp
