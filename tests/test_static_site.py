"""Regression checks for the site's static markup and local files."""

from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
import posixpath
import unittest
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
PAGE_PAIRS = (("index.html", "index-en.html"), ("hakkimda.html", "hakkimda-en.html"))
LANGUAGES = ("tr", "en")
LANGUAGE_LABELS = {"tr": "TR – Türkçe", "en": "EN – English"}
PAGES = {
    page: (language, pair)
    for pair in PAGE_PAIRS
    for page, language in zip(pair, LANGUAGES)
}
STYLESHEETS = ("assets/css/site.css", "assets/css/tailwind.css")
NAVIGATION = "assets/js/navigation.js"
RESUME = "Resume.pdf"
ASSETS = (*PAGES, *STYLESHEETS, NAVIGATION, "profil.jpg", RESUME)
EMAIL = "berkyagizkalafat@gmail.com"
SKIP_LABELS = {"tr": "Ana içeriğe geç", "en": "Skip to main content"}
SOCIAL_PROFILES = {
    "LinkedIn": ("www.linkedin.com", "/in/berkyagizkalafat"),
    "GitHub": ("github.com", "/berkyagizk"),
    "Instagram": ("www.instagram.com", "/berkyagizk"),
}
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
FOREIGN = {"svg", "math"}


@dataclass(eq=False)
class Element:
    tag: str
    attrs: dict
    line: int
    parent: "Element | None"
    text_parts: list[str] = field(default_factory=list)

    def attr(self, name):
        return self.attrs.get(name) or ""

    @property
    def text(self):
        return " ".join("".join(self.text_parts).split())

    def ancestors(self):
        ancestor = self.parent
        while ancestor is not None:
            yield ancestor
            ancestor = ancestor.parent

    def inside(self, element):
        return element in self.ancestors()

    @property
    def hidden(self):
        return any(
            "hidden" in node.attrs or node.attr("aria-hidden") == "true"
            for node in (self, *self.ancestors())
        )


class Page(HTMLParser):
    """Record explicit tags in these pages for basic structural checks."""

    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.ids = {}
        self.stack = []
        self.errors = []
        self.doctypes = []
        self.feed(path.read_text(encoding="utf-8"))
        self.close()
        self.errors.extend(f"line {node.line}: unclosed <{node.tag}>" for node in self.stack)

    def handle_decl(self, decl):
        if decl.lower().startswith("doctype"):
            self.doctypes.append(decl.lower().split())

    def record(self, tag, attrs):
        node = Element(tag, dict(attrs), self.getpos()[0], self.stack[-1] if self.stack else None)
        self.elements.append(node)
        if len(node.attrs) != len(attrs):
            self.errors.append(f"line {node.line}: duplicate attribute on <{tag}>")
        if "id" in node.attrs:
            ident = node.attr("id")
            if ident in self.ids:
                self.errors.append(
                    f"line {node.line}: duplicate ID {ident!r} (first used on line {self.ids[ident].line})"
                )
            self.ids.setdefault(ident, node)
        return node

    def handle_starttag(self, tag, attrs):
        node = self.record(tag, attrs)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = self.record(tag, attrs)
        if tag not in VOID | FOREIGN and not any(n.tag in FOREIGN for n in self.stack):
            self.errors.append(f"line {node.line}: use an explicit closing tag for <{tag}>")

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1].tag == tag:
            self.stack.pop()
        else:
            expected = f"</{self.stack[-1].tag}>" if self.stack else "no closing tag"
            self.errors.append(f"line {self.getpos()[0]}: found </{tag}>, expected {expected}")

    def handle_data(self, data):
        for node in self.stack:
            node.text_parts.append(data)

    def tags(self, tag):
        return [node for node in self.elements if node.tag == tag]


def local_target(page, url):
    """Return a repository path and decoded fragment, or None for an external URL."""
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return None
    path = unquote(parts.path, errors="strict")
    if path.startswith("/") or any(char in path for char in "\\:\0"):
        raise ValueError("use a relative site URL")
    relative = posixpath.normpath(posixpath.join(posixpath.dirname(page), path)) if path else page
    target = ROOT / relative
    if not target.resolve().is_relative_to(ROOT):
        raise ValueError("target is outside the site")
    if target.is_dir():
        target /= "index.html"
    return target, unquote(parts.fragment, errors="strict")


class StaticSiteTests(unittest.TestCase):
    def setUp(self):
        self.pages = {}

    def page(self, name):
        if name not in self.pages:
            self.pages[name] = Page(ROOT / name)
        return self.pages[name]

    def one(self, nodes, name, description):
        self.assertEqual(len(nodes), 1, f"{name}: expected one {description}, found {len(nodes)}")
        return nodes[0]

    def nav(self, name, page):
        navs = [node for node in page.tags("nav") if "data-site-nav" in node.attrs]
        return self.one(navs, name, "site navigation landmark")

    def test_runtime_assets_exist(self):
        for name in ASSETS:
            with self.subTest(asset=name):
                self.assertTrue((ROOT / name).is_file(), f"missing runtime asset {name}")

    def test_document_structure_and_unique_ids(self):
        for name in PAGES:
            with self.subTest(page=name):
                page = self.page(name)
                self.assertFalse(page.errors, f"{name}:\n" + "\n".join(page.errors))
                self.assertEqual(page.doctypes, [["doctype", "html"]], f"{name}: expected HTML doctype")
                html = self.one(page.tags("html"), name, "<html>")
                head = self.one(page.tags("head"), name, "<head>")
                body = self.one(page.tags("body"), name, "<body>")
                title = self.one(page.tags("title"), name, "<title>")
                self.assertIsNone(html.parent, f"{name}: <html> must be at the root")
                self.assertIs(head.parent, html, f"{name}: <head> must be inside <html>")
                self.assertIs(body.parent, html, f"{name}: <body> must be inside <html>")
                self.assertTrue(title.parent is head and title.text, f"{name}: title must be in <head>")

    def test_local_references_and_fragments(self):
        for name in PAGES:
            for node in self.page(name).elements:
                for attr in (key for key in ("href", "src") if key in node.attrs):
                    url = node.attr(attr)
                    where = f"{name}:{node.line} <{node.tag}> {attr}={url!r}"
                    with self.subTest(reference=where):
                        try:
                            resolved = local_target(name, url)
                        except ValueError as error:
                            self.fail(f"{where}: {error}")
                        if resolved is None:
                            continue
                        target, fragment = resolved
                        target_name = target.relative_to(ROOT).as_posix()
                        self.assertTrue(target.is_file(), f"{where}: missing local target {target_name}")
                        disk_name = target.resolve().relative_to(ROOT).as_posix()
                        if disk_name.casefold() == target_name.casefold():
                            self.assertEqual(target_name, disk_name, f"{where}: local path casing must match disk")
                        if fragment and target.suffix.lower() in {".html", ".htm"}:
                            if fragment not in self.page(target_name).ids:
                                self.fail(f"{where}: missing fragment ID {fragment!r} in {target_name}")

    def test_main_landmark_and_localized_skip_link(self):
        for name, (language, _) in PAGES.items():
            with self.subTest(page=name):
                page = self.page(name)
                landmarks = [n for n in page.elements if n.tag == "main" or n.attr("role") == "main"]
                main = self.one(landmarks, name, "main landmark")
                self.assertEqual((main.tag, main.attr("id"), main.attr("tabindex")),
                                 ("main", "main-content", "-1"), f"{name}: keep the main skip target focusable")
                skip = self.one([a for a in page.tags("a") if "skip-link" in a.attr("class").split()],
                                name, "skip link")
                self.assertEqual(skip.text, SKIP_LABELS[language], f"{name}: incorrect localized skip label")
                self.assertEqual(local_target(name, skip.attr("href")), (ROOT / name, "main-content"),
                                 f"{name}: skip link must target main-content on this page")

    def test_bilingual_navigation(self):
        for name, (language, pair) in PAGES.items():
            with self.subTest(page=name):
                page = self.page(name)
                html = self.one(page.tags("html"), name, "<html>")
                self.assertEqual(html.attr("lang"), language, f"{name}: incorrect document language")
                nav = self.nav(name, page)
                links = [a for a in page.tags("a") if a.inside(nav) and "hreflang" in a.attrs]
                self.assertCountEqual([a.attr("hreflang") for a in links], LANGUAGES,
                                      f"{name}: expected one TR and one EN language link")
                for link in links:
                    code = link.attr("hreflang")
                    destination = pair[LANGUAGES.index(code)]
                    self.assertEqual(link.attr("lang"), code, f"{name}:{link.line}: incorrect link language")
                    self.assertEqual(link.attr("aria-label"), LANGUAGE_LABELS[code],
                                     f"{name}:{link.line}: incorrect accessible label on the {code.upper()} link")
                    self.assertEqual(local_target(name, link.attr("href")), (ROOT / destination, ""),
                                     f"{name}:{link.line}: {code.upper()} must link to {destination}")
                    expected_current = {"page"} if code == language else {"", "false"}
                    self.assertIn(link.attr("aria-current"), expected_current,
                                  f"{name}:{link.line}: incorrect aria-current on the {code.upper()} link")
                if name == "hakkimda-en.html":
                    brand = self.one([a for a in page.tags("a") if a.inside(nav)
                                      and "site-nav__brand" in a.attr("class").split()], name, "site-title link")
                    self.assertEqual(local_target(name, brand.attr("href")), (ROOT / "index-en.html", ""),
                                     f"{name}: site title must link to the English homepage")

    def test_mobile_disclosure_markup(self):
        for name in PAGES:
            with self.subTest(page=name):
                page = self.page(name)
                nav = self.nav(name, page)
                toggle = self.one([n for n in page.elements if n.inside(nav)
                                   and "site-nav__toggle" in n.attr("class").split()], name, "mobile toggle")
                self.assertEqual((toggle.tag, toggle.attr("type")), ("button", "button"),
                                 f"{name}:{toggle.line}: disclosure must be a native button")
                self.assertTrue(toggle.attr("aria-label").strip() or toggle.text,
                                f"{name}:{toggle.line}: disclosure button needs a name")
                self.assertIn("hidden", toggle.attrs,
                              f"{name}:{toggle.line}: disclosure button must be initially hidden")
                panel = page.ids.get(toggle.attr("aria-controls"))
                self.assertTrue(
                    panel and panel.inside(nav) and panel.tag == "ul" and panel.attr("id") == "site-nav-links",
                    f"{name}:{toggle.line}: aria-controls must target the site-nav-links navigation list",
                )
                self.assertFalse(panel.hidden, f"{name}:{panel.line}: navigation list must be initially exposed")
                self.assertEqual(toggle.attr("aria-expanded"), "true",
                                 f"{name}:{toggle.line}: aria-expanded must be true for the exposed list")

    def test_contact_and_resume_links(self):
        for name in PAGES:
            with self.subTest(page=name):
                page = self.page(name)
                mailto = [a for a in page.tags("a") if urlsplit(a.attr("href")).scheme == "mailto"]
                contact = self.one(mailto, name, "native email link")
                self.assertEqual(unquote(urlsplit(contact.attr("href")).path), EMAIL,
                                 f"{name}:{contact.line}: incorrect mailto recipient")
                self.assertNotIn("onclick", contact.attrs,
                                 f"{name}:{contact.line}: keep native email activation")
                self.assertTrue(any(p.text == EMAIL and not p.hidden for p in page.tags("p")),
                                f"{name}: missing visible fallback email address")
                nav = self.nav(name, page)
                downloads = [a for a in page.tags("a") if a.inside(nav)
                             and "site-nav__resume" in a.attr("class").split()]
                cv = self.one(downloads, name, "résumé link")
                self.assertEqual(local_target(name, cv.attr("href")), (ROOT / RESUME, ""),
                                 f"{name}:{cv.line}: résumé must link to the local {RESUME}")
                self.assertIn("download", cv.attrs, f"{name}:{cv.line}: résumé link needs download")

    def test_social_link_names_and_decorative_icons(self):
        for name in PAGE_PAIRS[0]:
            page = self.page(name)
            contact = page.ids.get("iletisim")
            self.assertIsNotNone(contact, f"{name}: missing contact section for social links")
            links = [a for a in page.tags("a") if a.inside(contact)]
            for service, (host, path) in SOCIAL_PROFILES.items():
                with self.subTest(page=name, service=service):
                    matches = []
                    for anchor in links:
                        url = urlsplit(anchor.attr("href"))
                        if url.hostname == host and url.path.rstrip("/") == path:
                            matches.append(anchor)
                    link = self.one(matches, name, f"{service} profile link")
                    self.assertTrue(link.attr("aria-label").strip(),
                                    f"{name}:{link.line}: {service} link needs a nonempty aria-label")
                    icons = [n for n in page.tags("svg") if n.inside(link)]
                    self.assertTrue(icons, f"{name}:{link.line}: {service} link is missing its icon")
                    for icon in icons:
                        self.assertEqual(icon.attr("aria-hidden"), "true",
                                         f"{name}:{icon.line}: decorative {service} SVG needs aria-hidden=true")

    def test_local_stylesheet_order_and_deferred_script(self):
        for path in STYLESHEETS:
            with self.subTest(asset=path):
                self.assertTrue((ROOT / path).read_bytes().strip(), f"{path}: stylesheet is empty")
        for name in PAGES:
            with self.subTest(page=name):
                page = self.page(name)
                css = [target[0] for link in page.tags("link")
                       if "stylesheet" in link.attr("rel").lower().split()
                       and (target := local_target(name, link.attr("href"))) is not None]
                custom, tailwind = (ROOT / path for path in STYLESHEETS)
                self.assertEqual(css.count(custom), 1, f"{name}: expected one local site.css stylesheet")
                self.assertEqual(css.count(tailwind), 1, f"{name}: expected one local tailwind.css stylesheet")
                self.assertLess(css.index(custom), css.index(tailwind), f"{name}: site.css must precede tailwind.css")
                scripts = page.tags("script")
                for script in scripts:
                    url = urlsplit(script.attr("src"))
                    self.assertFalse(url.hostname == "cdn.tailwindcss.com"
                                     or "@tailwindcss/browser" in unquote(url.path),
                                     f"{name}:{script.line}: remove the Tailwind Play CDN script")
                js = self.one([s for s in scripts if local_target(name, s.attr("src"))
                               == (ROOT / NAVIGATION, "")], name, "local navigation script")
                self.assertIn("defer", js.attrs, f"{name}:{js.line}: navigation script must be deferred")


if __name__ == "__main__":
    unittest.main()
