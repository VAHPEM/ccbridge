# -*- coding: utf-8 -*-
"""The board has one theme, a dark one, whatever the system asks for, and its colour tokens keep their contrast:
text at least 4.5 : 1, marks and lines that carry meaning at least 3 : 1."""
import json
import re
import unittest

from chrome_page import WEB
from test_web_board import read

from ccbridge import webremote

SHEETS = ("board.css", "shell.css", "map.css", "machine.css")

# (tokens, the surfaces they are drawn on, the least ratio). Borders that only frame something, empty tracks and chart
# gridlines carry no meaning; `--bd` as the terminal's ANSI "black" stays near the background, as in every dark terminal.
# `--mu` is page text; on the control faces (`--on`, `--btn`) the text is `--fg` (the chosen side row's count too).
# `--bg` is the text on a filled button or page number.
PAIRS = [
    ("--fg --ac --ok --run --bad --needfg --logfg --tcyan", "--bg --sub --inset --hover --on --btn", 4.5),
    ("--mu --lineno", "--bg --sub --inset --hover", 4.5),
    ("--need", "--bg --sub --inset", 3),
    ("--bg", "--ac --bad", 4.5),
    ("--p-fg --p-hi --p-mu --p-mu2 --t-ok --t-run --t-need", "--p-bg --p-rail --p-panel --p-row --p-btn --p-seg", 4.5),
    ("--c-1 --c-2 --c-3 --c-4 --c-5 --c-6 --c-7 --c-ok --c-run --c-need", "--p-bg --p-rail --p-panel", 3),
    ("--c-1", "--p-seg", 3),
    ("--p-thin", "--p-bg --p-panel", 3),
    ("--p-cell", "--p-bg --p-panel --p-seg", 3),
    ("--a-fg --a-hi --a-mu --a-slowt", "--a-board --a-node --a-off --a-card --a-tip", 4.5),
    ("--a-way --a-plan --a-ring", "--a-board --a-node --a-off", 3),
    ("--a-idle", "--a-board --a-off", 3),
    ("--a-on --a-slow", "--a-board --a-node --a-card", 3),
    ("--m-fg --m-hi --m-mu --m-mu2 --m-soft --m-ac --m-bad", "--m-bg --m-card", 4.5),
    ("--m-ok --m-warn --m-bad --m-off --m-bar", "--m-bg --m-card", 3),
]


def tokens():
    out = {}
    for name in SHEETS:
        css = re.sub(r"/\*.*?\*/", "", read(name), flags=re.S)
        for token, value in re.findall(r"(?<![\w-])(--[\w-]+):\s*([^;{}]+)", css):
            if name == "board.css" and token in out:
                continue                              # a later rule's local value, not :root's
            out.setdefault(token, value.strip())
    return out


def colour(all_, value):
    """A token's value -> #rrggbb, through var(--other[, fallback])."""
    m = re.fullmatch(r"var\((--[\w-]+)(?:,.*)?\)", value)
    if m:
        return colour(all_, all_[m.group(1)])
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise AssertionError("not an opaque colour: " + value)
    return value


def luminance(hexa):
    parts = [int(hexa[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class Contrast(unittest.TestCase):
    def test_theme_contrast_of_the_tokens(self):
        all_, low, seen = tokens(), [], 0
        for fgs, bgs, least in PAIRS:
            for fg in fgs.split():
                for bg in bgs.split():
                    got = ratio(colour(all_, all_[fg]), colour(all_, all_[bg]))
                    seen += 1
                    if got < least:
                        low.append("%s on %s: %.2f < %s" % (fg, bg, got, least))
        self.assertEqual(low, [])
        self.assertGreater(seen, 150)

    def test_theme_contrast_formula(self):
        self.assertAlmostEqual(ratio("#000000", "#ffffff"), 21.0)
        self.assertAlmostEqual(ratio("#777777", "#ffffff"), 4.48, places=2)


def rules():
    """(sheet, selector, {property: value}) of every style rule."""
    for name in sorted(p.name for p in WEB.glob("*.css")):
        css = re.sub(r"/\*.*?\*/", "", read(name), flags=re.S)
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            decls = (d.split(":", 1) for d in body.split(";") if ":" in d)
            yield name, selector.strip(), {k.strip(): v.strip() for k, v in decls}


def opaque(all_, value):
    """#rrggbb of a rule's colour, or None (transparent, inherit, a local variable)."""
    if re.fullmatch(r"#[0-9a-fA-F]{3}", value):
        value = "#" + "".join(c * 2 for c in value[1:])
    try:
        return colour(all_, value)
    except (AssertionError, KeyError):
        return None


class Rules(unittest.TestCase):
    """What the tokens alone cannot show: the pairs a rule makes itself, and faded text."""

    def test_theme_contrast_of_a_rule_s_own_text_and_background(self):
        all_, low, seen = tokens(), [], 0
        for name, selector, decls in rules():
            fg = opaque(all_, decls.get("color", ""))
            bg = opaque(all_, decls.get("background", ""))
            if fg and bg and "disabled" not in selector:
                seen += 1
                if ratio(fg, bg) < (3 if selector == ".dclose" else 4.5):     # the dialog's x: a mark, not text
                    low.append("%s %s: %.2f" % (name, selector, ratio(fg, bg)))
        self.assertEqual(low, [])
        self.assertGreater(seen, 10)
        count = [d for n, s, d in rules() if n == "board.css" and s == ".side a.on .n"]
        self.assertEqual(count, [{"color": "var(--fg)"}])

    def test_theme_no_text_is_faded(self):
        # disabled controls, the ornament before a row's figure, and the chart's cross-hair and range bar (no text)
        allowed = re.compile(r"disabled|::before$|^\.hcross$|^\.eu-range$")
        faded = []
        for name, selector, decls in rules():
            if float(decls.get("opacity", "1")) in (0.0, 1.0):     # 0 is hidden, not faded
                continue
            if not all(allowed.search(s.strip()) for s in selector.split(",")):
                faded.append("%s %s" % (name, selector))
        self.assertEqual(faded, [])


class OneTheme(unittest.TestCase):
    def test_theme_no_page_asks_what_the_system_wants(self):
        files = [p for p in WEB.glob("*") if p.suffix in (".css", ".js", ".html", ".webmanifest")]
        self.assertGreater(len(files), 30)
        for p in files:
            text = p.read_text(encoding="utf-8")
            self.assertNotIn("prefers-color-scheme", text, p.name)
            self.assertNotRegex(text, r"color-scheme\s*:\s*(light|normal)", p.name)

    def test_theme_dark_before_any_stylesheet_arrives(self):
        meta = '<meta name="color-scheme" content="dark">'
        self.assertIn(meta, read("index.html"))
        self.assertIn(meta, webremote.PAIR_HTML.decode())
        manifest = json.loads(read("manifest.webmanifest"))
        metas = re.findall(r'<meta name="theme-color" content="(#[0-9a-f]{6})">', read("index.html"))
        self.assertEqual(len(metas), 1)
        for c in (manifest["background_color"], manifest["theme_color"], metas[0]):
            self.assertLess(luminance(c), 0.05, c)


if __name__ == "__main__":
    unittest.main()
