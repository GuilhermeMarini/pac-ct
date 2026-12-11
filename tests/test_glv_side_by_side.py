"""Two diagrams side by side in the GLV: what can break in silence.

The behaviour lives in `web/static/js/glv/dashboard.js` and nothing in this
suite runs JavaScript -- it was verified in a browser (see
docs/ENGINEERING-NOTES.md). Pinned here are the failures that answer 200 and
show nothing: a hook the script reads and the template no longer has (`null`
at the top level, and the whole screen comes up blank), and the two things the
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
    assert len(classes) >= 6 and len(actions) == 3
    for name in classes:
        assert f'class="{name}"' in tpl, name
    for name in actions:
        assert f'data-act="{name}"' in tpl, name
    assert HTML.index("</template>") < HTML.index("/static/js/glv/dashboard.js")


def test_each_pane_scrolls_on_its_own():
    """The scroll belongs to each pane and is never linked, not even with
    "Vincular" on -- page and zoom are. The area around them must not scroll
    either, or one wheel turn would move both drawings."""
    assert "overflow: auto" in _rule(".pane-view")
    assert "overflow: hidden" in _rule("#viewer")
    assert "addEventListener('scroll'" not in JS


def test_the_page_strip_height_is_reserved_wherever_it_can_change():
    """Focus moves on `mousedown` and the strip changes owner with it. When the
    two GLEs wrap into a different number of rows the drawings slide between
    press and release, and the click lands on another block."""
    body = JS[JS.index("function reserveStrip()"):JS.index("function markPageButton()")]
    assert "for (const p of shown)" in body
    for where in ("function applyMeta(", "function closePane("):
        start = JS.index(where)
        assert "reserveStrip()" in JS[start:JS.index("\n}\n", start)], where
    assert re.search(r"addEventListener\('resize', \(\) => \{ reserveStrip\(\)", JS)
    # The note and search dots must not widen a button, or the reserved height
    # is wrong the moment one lights up.
    assert "position: absolute" in _rule(
        "body.two-panes #pages button::before, body.two-panes #pages button::after")
    # Without this the spare row would stretch the buttons instead.
    assert "align-content: flex-start" in _rule("#pages")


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
