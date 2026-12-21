"""Chromium regressions for the static portfolio. Run this file explicitly."""

import base64
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import tempfile
import unittest

from _chrome import (
    CSS, FONT, MIME, PAGES, SCRIPT, chrome_executable, open_chrome, serve_site,
    temporary_parent, wait_for,
)


ROOT = Path(__file__).resolve().parents[2]
MOBILE = (390, 844)
DESKTOP = (1280, 800)
TOGGLE = ".site-nav__toggle"
FIRST_LINK = "#site-nav-links li:first-child a"
PROJECT = '#projeler a[class~="hover:-translate-y-1"]'

# These probes read rendered state. Keyboard actions always go through CDP Input.
LAYOUT = """
(() => {
    const viewport = [innerWidth, innerHeight];
    const page = document.documentElement;
    const sheets = [...document.styleSheets].filter(s => s.href?.startsWith(location.origin + '/'))
        .map(s => [new URL(s.href).pathname, s.cssRules.length]);
    const body = getComputedStyle(document.body);
    const nav = getComputedStyle(document.querySelector('nav'));
    const portrait = document.querySelector('img[src="profil.jpg"]');
    return [viewport, page.clientWidth, page.scrollWidth, sheets, body.backgroundColor,
            body.fontFamily, nav.display, portrait?.naturalWidth ?? 0];
})()
"""
MENU = """
(() => {
    const button = document.querySelector('.site-nav__toggle');
    const panel = document.querySelector('#site-nav-links');
    const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
    return [visible(button), button.getAttribute('aria-expanded'), visible(panel)];
})()
"""


class BrowserSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        executable = chrome_executable()
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        cls.origin, cls.server_events = resources.enter_context(serve_site(ROOT))
        print(f"\nPreview {cls.origin}", flush=True)
        cls.browser = resources.enter_context(open_chrome(executable, ROOT, cls.origin))
        print(f"Browser {cls.browser.version} | {executable}", flush=True)

    def inspect(self, expression):
        return self.browser.inspect(expression)

    def expect(self, expression, expected, condition):
        return wait_for(lambda: self.inspect(expression), f"{condition}; expected {expected!r}",
                        accept=lambda observed: observed == expected)

    @contextmanager
    def case(self, page, size, action, *, scripts=True):
        with ExitStack() as context:
            try:
                self.browser.reset()
                self.server_events.clear()
                self.browser.viewport(*size)
                if not scripts:
                    self.browser.cdp.call("Emulation.setScriptExecutionDisabled", value=True)
                self.browser.navigate(self.origin + "/" + page)
                self.assertEqual(self.inspect("[innerWidth, innerHeight]"), list(size))
                # A failure before yield must reach unittest directly.
                context.enter_context(self.subTest(page=page, viewport=size, action=action))
                yield
                self.browser.finish_case()
            except Exception as error:
                try:
                    self._diagnostics(error, page, size, action)
                finally:
                    # Retain request identities for late responses during the next reset.
                    self.browser.errors.clear()
                raise

    def _diagnostics(self, error, page, size, action):
        error.add_note(f"Page {page}; requested viewport {size[0]}x{size[1]}; action {action}")
        try:
            folder = Path(tempfile.mkdtemp(prefix="portfolio-06b-failure-", dir=temporary_parent(ROOT)))
            error.add_note(f"Diagnostics: {folder}")
            data = {"page": page, "requested_viewport": size, "action": action,
                    "failure": str(error), "browser": self.browser.version,
                    "events": list(self.browser.events), "errors": list(self.browser.errors),
                    "server": list(self.server_events)}
            try:
                data["observed"] = self.inspect("({url: location.href, viewport: [innerWidth, innerHeight], "
                                                "focus: document.activeElement?.outerHTML.slice(0, 220)})")
                screenshot = self.browser.cdp.call("Page.captureScreenshot", format="png")
                (folder / "failure.png").write_bytes(base64.b64decode(screenshot["data"], validate=True))
            except Exception as capture_error:
                data["capture_error"] = str(capture_error)
            (folder / "diagnostics.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as diagnostic_error:
            error.add_note(f"Diagnostic collection failed: {diagnostic_error}")

    def assets_and_layout(self, page, size, *, scripts=True):
        names = [page, *CSS]
        if scripts:
            names.append(SCRIPT)
        if page in PAGES[:2]:
            names.append("profil.jpg")
        for name in names:
            self.assertEqual(self.browser.responses.get(self.origin + "/" + name), (200, MIME[name]),
                             f"expected HTTP 200 with MIME {MIME[name]} for {name}")
        viewport, client, scroll, sheets, background, typography, nav, portrait = self.inspect(LAYOUT)
        self.assertEqual(viewport, list(size))
        self.assertLessEqual(scroll, client, "expected the page to fit the viewport without horizontal scrolling")
        self.assertEqual([path for path, count in sheets], ["/" + path for path in CSS])
        self.assertTrue(all(count > 0 for path, count in sheets), f"expected nonempty CSSOM, got {sheets}")
        self.assertEqual(background, "rgb(17, 24, 39)", "expected Tailwind dark body background")
        self.assertIn("Inter", typography, "expected the custom font stack")
        self.assertEqual(nav, "grid" if size[0] < 1024 else "flex", "expected responsive custom nav layout")
        if page in PAGES[:2]:
            self.assertGreater(portrait, 0, "expected a decoded portrait")

    def menu(self, *, button, expanded):
        self.expect(MENU, [button, str(expanded).lower(), expanded], "disclosure visibility and ARIA state")

    def tab_to(self, selector):
        for _ in range(16):
            if self.focused(selector):
                return
            self.browser.key("Tab")
        self.fail(f"expected Tab to reach {selector}; observed "
                  f"{self.inspect('document.activeElement?.outerHTML.slice(0, 200)')!r}")

    def focused(self, selector):
        return self.inspect(f"document.activeElement?.matches({json.dumps(selector)})")

    def check_focus(self, selector):
        self.expect(f"document.activeElement?.matches({json.dumps(selector)})", True,
                    f"keyboard focus on {selector}")

    def language(self, language, page):
        expression = """
        [...document.querySelectorAll('.site-nav__languages [aria-current="page"]')]
            .map(a => [a.hreflang, a.href])
        """
        self.assertEqual(self.inspect(expression), [[language, self.origin + "/" + page]])

    def follow_language(self, language, page):
        self.tab_to(f'.site-nav__languages [hreflang="{language}"]')
        self.browser.key("Enter")
        self.browser.loaded(self.origin + "/" + page)
        self.language(language, page)

    def skip(self, label):
        self.browser.key("Tab")
        self.check_focus(".skip-link")
        self.assertEqual(self.inspect("document.activeElement.textContent.trim()"), label)
        self.browser.key("Enter")
        self.expect("location.hash", "#main-content", "skip-link destination")
        self.check_focus("main#main-content")

    def test_a_page_loading_and_responsive_layout(self):
        for page in PAGES:
            for size in (MOBILE, DESKTOP):
                with self.case(page, size, "load document, CSS, and responsive navigation"):
                    self.assets_and_layout(page, size)
                    self.menu(button=size == MOBILE, expanded=size == DESKTOP)

    def test_b_mobile_disclosure_and_responsive_resizing(self):
        with self.case("index.html", MOBILE, "keyboard disclosure and 1023/1024 breakpoint"):
            self.menu(button=True, expanded=False)
            self.tab_to(TOGGLE)
            self.browser.key("Enter")
            self.menu(button=True, expanded=True)
            self.browser.key("Tab")
            self.check_focus(FIRST_LINK)
            self.browser.key("Escape")
            self.menu(button=True, expanded=False)
            self.check_focus(TOGGLE)
            self.browser.key("Space")
            self.menu(button=True, expanded=True)
            self.browser.key("Space")
            self.menu(button=True, expanded=False)

            self.browser.viewport(1023, 844)
            self.expect("innerWidth", 1023, "viewport below navigation breakpoint")
            self.menu(button=True, expanded=False)
            self.check_focus(TOGGLE)
            self.browser.viewport(1024, 844)
            self.expect("innerWidth", 1024, "viewport at navigation breakpoint")
            self.menu(button=False, expanded=True)
            self.check_focus(FIRST_LINK)
            self.browser.viewport(1023, 844)
            self.expect("innerWidth", 1023, "viewport shrunk below navigation breakpoint")
            self.menu(button=True, expanded=True)
            self.check_focus(FIRST_LINK)
            self.browser.key("Escape")
            self.menu(button=True, expanded=False)
            self.check_focus(TOGGLE)

    def test_c_local_and_bilingual_navigation(self):
        with self.case("index.html", MOBILE, "TR to EN and EN to TR"):
            self.language("tr", "index.html")
            self.follow_language("en", "index-en.html")
            self.follow_language("tr", "index.html")
        for page, label in zip(PAGES[:2], ("Ana içeriğe geç", "Skip to main content")):
            with self.case(page, MOBILE, "localized skip link"):
                self.skip(label)
        with self.case("index.html", MOBILE, "mobile section fragment and heading focus"):
            self.tab_to(TOGGLE)
            self.browser.key("Enter")
            self.tab_to('#site-nav-links a[href="#projeler"]')
            self.browser.key("Enter")
            self.expect("location.hash", "#projeler", "project-section destination")
            self.check_focus("#projeler h2")
            self.menu(button=True, expanded=False)
        with self.case("hakkimda-en.html", DESKTOP, "English About logo destination"):
            self.tab_to(".site-nav__brand")
            self.browser.key("Enter")
            self.browser.loaded(self.origin + "/index-en.html")
            self.language("en", "index-en.html")

    def test_d_javascript_disabled_fallback(self):
        for page, label in zip((*PAGES[:2], PAGES[3]),
                               ("Ana içeriğe geç", "Skip to main content", "Skip to main content")):
            size = (320, 800) if page in PAGES[:2] else DESKTOP
            with self.case(page, size, "native navigation without page JavaScript", scripts=False):
                self.assets_and_layout(page, size, scripts=False)
                self.menu(button=False, expanded=True)
                self.tab_to(FIRST_LINK)
            with self.case(page, size, "native skip without page JavaScript", scripts=False):
                self.skip(label)
            with self.case(page, size, "native language switch without page JavaScript", scripts=False):
                language = "tr" if "-en" in page else "en"
                destination = {"index.html": "index-en.html", "index-en.html": "index.html",
                               "hakkimda-en.html": "hakkimda.html"}[page]
                self.follow_language(language, destination)
                self.menu(button=False, expanded=True)

    def test_e_off_origin_requests_and_fallback_typography(self):
        with self.case("index.html", MOBILE, "off-origin font blocked; local CSS and menu work"):
            self.assets_and_layout("index.html", MOBILE)
            self.assertTrue(self.browser.blocked_fonts, f"expected the known font request to be blocked: {FONT}")
            self.assertNotIn(FONT, self.browser.responses, "the blocked font stylesheet must not load")
            self.assertTrue(self.inspect("[...document.fonts].every(f => f.family !== 'Inter' || f.status !== 'loaded')"))
            self.assertIn("sans-serif", self.inspect("getComputedStyle(document.body).fontFamily"))
            self.tab_to(TOGGLE)
            self.browser.key("Enter")
            self.menu(button=True, expanded=True)

    def test_f_motion_and_forced_colors(self):
        with self.case("index.html", MOBILE, "normal, reduced, and restored motion"):
            project = f"document.querySelector({json.dumps(PROJECT)})"
            x, y = self.inspect(f"""(() => {{
                const el = {project};
                el.scrollIntoView({{block: "center", behavior: "instant"}});
                const rect = el.getBoundingClientRect();
                return [rect.x + rect.width / 2, rect.y + rect.height / 2];
            }})()""")
            self.browser.move(x, y)
            styles = f"getComputedStyle({project})"
            animated = (f"{project}.matches(':hover') && "
                        f"{styles}.transitionDuration.split(',').some(t => parseFloat(t) > 0) && "
                        f"{styles}.transform !== 'none' && new DOMMatrixReadOnly({styles}.transform).m42 < -1")
            self.expect(animated, True, "normal hover has a transition and decorative upward transform")
            self.browser.media(motion="reduce")
            self.expect("matchMedia('(prefers-reduced-motion: reduce)').matches", True, "reduced motion emulation")
            self.expect(f"[{styles}.transitionDuration, {styles}.transform]", ["0s", "none"], "reduced hover motion")
            self.browser.media()
            self.expect(animated, True, "restored hover transition and transform")

        with self.case("index.html", MOBILE, "forced-colors boundaries and keyboard focus"):
            self.browser.media(colors="active")
            self.expect("matchMedia('(forced-colors: active)').matches", True, "forced colors emulation")
            self.browser.key("Tab")
            self.check_focus(".skip-link")
            self.visible_outline()
            self.tab_to(TOGGLE)
            self.visible_outline()
            for selector in (TOGGLE, '[hreflang="tr"]', 'a[href^="mailto:"]'):
                self.control_boundary(selector, "solid")
            self.assertNotEqual(self.inspect("getComputedStyle(document.querySelector('.site-nav__toggle path')).stroke"),
                                "none", "expected a painted menu icon")
            self.browser.key("Enter")
            self.menu(button=True, expanded=True)
            self.control_boundary(TOGGLE, "dashed")
            self.control_boundary(".site-nav__resume", "solid")

    def visible_outline(self):
        self.assertTrue(self.inspect("""(() => {
            const el = document.activeElement;
            const css = getComputedStyle(el);
            return el.matches(':focus-visible') && css.outlineStyle !== 'none'
                && parseFloat(css.outlineWidth) > 0 && css.outlineColor !== 'transparent'
                && css.clipPath === 'none';
        })()"""), "expected a visible keyboard focus outline")

    def control_boundary(self, selector, style):
        expression = f"""(() => {{
            const css = getComputedStyle(document.querySelector({json.dumps(selector)}));
            return [css.borderTopStyle, parseFloat(css.borderTopWidth) > 0];
        }})()"""
        self.expect(expression, [style, True], f"visible forced-colors boundary on {selector}")


if __name__ == "__main__":
    # Direct execution is required; this directory intentionally has no __init__.py.
    run = unittest.main(exit=False)
    if not run.result.wasSuccessful():
        raise SystemExit(1)
    if not run.result.testsRun or run.result.skipped:
        raise SystemExit("required browser regression tests did not run")
