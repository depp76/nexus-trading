"""tests/test_fonts.py — the app's font family per operating system (fonts.py, 2026-12-17)."""
import sys
import warnings

import pytest

import fonts


def test_windows_keeps_malgun_gothic_semilight_alone():
    assert fonts.font_families("win32") == ["Malgun Gothic Semilight", "맑은 고딕 Semilight", "Malgun Gothic"]
    assert fonts.font_style("win32") == ("light", "Semilight")


def test_macos_uses_apple_sd_gothic_neo_then_fallbacks():
    fams = fonts.font_families("darwin")
    assert fams[:2] == ["Apple SD Gothic Neo", "AppleGothic"]
    assert fams[2:] == fonts.SHARED_FALLBACKS
    assert fonts.font_style("darwin") == ("normal", "")


def test_linux_and_unknown_systems():
    assert fonts.font_families("linux")[0] == "Noto Sans CJK KR"
    assert fonts.font_families("freebsd14") == fonts.font_families("linux")


def test_preferred_family_comes_first_everywhere(monkeypatch):
    monkeypatch.setattr(fonts, "PREFERRED_FAMILIES", ["Pretendard"])
    for platform in ("win32", "darwin", "linux"):
        fams = fonts.font_families(platform)
        assert fams[0] == "Pretendard"
        assert fams.count("Pretendard") == 1
        assert fonts.font_style(platform) == ("normal", "")


def test_the_ui_uses_this_systems_list():
    from ui.common import FONT_FAMILIES, FONT_FAMILY_CSS
    assert FONT_FAMILIES == fonts.font_families(sys.platform)
    assert FONT_FAMILY_CSS.startswith(f"font-family: '{FONT_FAMILIES[0]}'")


def test_matplotlib_draws_hangul_without_missing_glyph_warnings():
    # The Mac mini's test run warned "Glyph ... missing from font(s) DejaVu Sans" over a
    # thousand times before fonts.py: the chart family must resolve to a face with Hangul.
    from matplotlib import font_manager
    from matplotlib.ft2font import FT2Font
    from ui.common import apply_matplotlib_font
    apply_matplotlib_font()
    path = font_manager.findfont(font_manager.FontProperties(family=fonts.font_families()),
                                 fallback_to_default=False)
    if "dejavu" in path.lower():
        pytest.fail(f"no Korean family of {fonts.font_families()} is installed for matplotlib: {path}")
    assert FT2Font(path).get_char_index(ord("가")) != 0
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    fig = Figure()
    canvas = FigureCanvasAgg(fig)          # no pyplot: the session's backend is left alone
    fig.add_subplot().set_title("삼성전자 이동평균")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        canvas.draw()
    assert not [w for w in caught if "missing from font" in str(w.message)]
