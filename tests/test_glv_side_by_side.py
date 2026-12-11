"""Two diagrams side by side in the GLV: what can break in silence.

The behaviour lives in `web/static/js/glv/dashboard.js` and nothing in this
suite runs JavaScript -- it was verified in a browser (see
docs/ENGINEERING-NOTES.md). Pinned here are the failures that answer 200 and
show nothing: a hook the script reads and the template no longer has (`null`
at the top level, and the whole screen comes up blank), and the things the
feature rests on that a later edit could undo without noticing.
"""
from __future__ import annotations

import logging
import re

from pacct.paths import STATIC_DIR
from pacct.web import glv
from pacct.web.glv.link import RelayLink

HTML = glv.load_template("dashboard.html")
JS = (STATIC_DIR / "js" / "glv" / "dashboard.js").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    m = re.search(r"^  " + re.escape(selector) + r" \{(.*?)\}", HTML, re.S | re.M)
    assert m, f"the rule for {selector} is gone"
    return m.group(1)


def test_every_id_the_script_asks_for_is_in_the_page():
    asked = set(re.findall(r"getElementById\('([^']+)'\)", JS))
    present = set(re.findall(r'\bid="([^"]+)"', HTML))
    assert len(asked) > 40, "the pattern stopped matching the script"
    assert asked - present == set()


def test_the_pane_template_has_every_part_makepane_reads():
    """`makePane` runs at the top level: one `null` here is a blank screen."""
    tpl = HTML[HTML.index('<template id="pane-tpl">'):HTML.index("</template>")]
    make = JS[JS.index("function makePane()"):JS.index("function noValues()")]
    classes = re.findall(r"q\('\.([\w-]+)'\)", make)
    actions = re.findall(r"""q\('\[data-act="(\w+)"\]'\)""", make)
    assert len(classes) >= 7 and actions == ["close"]
    for name in classes:
        assert f'class="{name}"' in tpl, name
    # The zoom buttons are read by `setupZoom`, also at the top level.
    zoom = re.findall(r"\w+: q\('(\w+)'\)", JS[JS.index("function setupZoom()"):])
    assert zoom == ["out", "level", "in", "width", "page"]
    for name in actions + zoom:
        assert f'data-act="{name}"' in tpl, name
    assert HTML.index("</template>") < HTML.index("/static/js/glv/dashboard.js")


def test_nothing_links_one_pane_to_the_other():
    """Page, zoom, scroll and search belong to each pane, by explicit request:
    1.15.0 shipped a "Vincular" button that tied the first two, and it was
    taken out."""
    assert "Vincular" not in HTML
    # The page strip and the zoom buttons come with the pane, not with the page.
    tpl = HTML[HTML.index('<template id="pane-tpl">'):HTML.index("</template>")]
    for part in ('class="page-strip"', 'class="zoom-group"'):
        assert part in tpl
        assert HTML.count(part) == 1, f"{part} exists outside the pane"
    # `otherPane` is how one pane reaches the other. Opening a page, zooming and
    # searching have no business calling it.
    for start, end in (("async function loadPage(", "\n}\n"),
                       ("(function setupVarSearch()", "\n})();\n"),
                       ("(function setupZoom()", "\n})();\n")):
        at = JS.index(start)
        assert "otherPane(" not in JS[at:JS.index(end, at)], start


def test_each_pane_scrolls_on_its_own():
    """The area around the panes must not scroll, or one wheel turn would move
    both drawings."""
    assert "overflow: auto" in _rule(".pane-view")
    assert "overflow: hidden" in _rule("#viewer")
    assert "addEventListener('scroll'" not in JS


def test_the_page_strip_of_a_pane_does_not_eat_the_drawing():
    """A 41-page GLE wraps into many rows in half a screen: the strip has a
    ceiling and scrolls. And its dots must not widen a button, or one search
    adds a row and every block moves down."""
    strip = _rule(".pane .page-strip")
    assert "max-height" in strip and "overflow-y: auto" in strip
    assert "position: absolute" in _rule(
        ".pane .page-strip button::before, .pane .page-strip button::after")


def test_two_diagrams_on_one_relay_do_not_evict_each_others_bits():
    """Side by side, the same relay serves two open pages at once. In the 3xx
    and MMS modes only the wanted bits are read, so the second page's request
    has to ADD to the first one's -- replacing it would freeze one drawing."""
    link = RelayLink("192.0.2.10", 23, logging.getLogger("test"))
    link.set_wanted_bits("d1", {"PSV01", "PSV02"})
    link.set_wanted_bits("d2", {"PSV02", "PLT04"})
    assert link.state.wanted_bits == {"PSV01", "PSV02", "PLT04"}
    # One of them turns the page; the other's bits are untouched.
    link.set_wanted_bits("d2", {"LT1"})
    assert link.state.wanted_bits == {"PSV01", "PSV02", "LT1"}
