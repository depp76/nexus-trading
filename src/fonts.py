"""fonts.py — the app's one font family, picked per operating system (Qt-free).

The one place that says which face the app draws Korean text in: Qt widgets and
inline stylesheets (ui/common.py create_font / FONT_FAMILY_CSS) and matplotlib
charts (ui/common.py apply_matplotlib_font) all take their family list from
`font_families()`.

- Windows: Malgun Gothic Semilight, as since 2026-09-19 (user direction; the three
  names are the same face under Qt's English / Korean family names plus the plain
  family).
- macOS: Apple SD Gothic Neo, then AppleGothic (server migration prep, 2026-12-17:
  without a Korean family matplotlib fell back to DejaVu Sans and warned "Glyph ...
  missing from font(s) DejaVu Sans" over a thousand times in a test run).
- Linux: Noto Sans CJK KR, then NanumGothic.

Off Windows the list ends with SHARED_FALLBACKS, open / web fonts that may be
installed, so a machine without its own first choice still finds a Korean face.
Windows keeps exactly its three names (its look is unchanged by this module). To draw one
family on every system (e.g. a web font such as Pretendard, later), put it in
PREFERRED_FAMILIES: it then comes first everywhere.
"""
import sys

# Families tried before the system's own, on every system. Empty: each system uses its own face.
PREFERRED_FAMILIES: list[str] = []

# The system's own Korean face(s), by sys.platform prefix.
_SYSTEM_FAMILIES = {
    "win32": ["Malgun Gothic Semilight", "맑은 고딕 Semilight", "Malgun Gothic"],
    "darwin": ["Apple SD Gothic Neo", "AppleGothic"],
    "linux": ["Noto Sans CJK KR", "NanumGothic"],
}

# Tried after the system's own: web / open fonts that may be installed anywhere.
SHARED_FALLBACKS = ["Pretendard", "Noto Sans KR", "NanumGothic"]

# The face's text weight and Qt style name, by sys.platform prefix: Malgun Gothic's
# Semilight face is a "light" weight with its own style name; elsewhere the regular face.
_SYSTEM_STYLES = {
    "win32": ("light", "Semilight"),
}
_DEFAULT_STYLE = ("normal", "")


def _system_key(platform: str) -> str:
    for key in _SYSTEM_FAMILIES:
        if platform.startswith(key):
            return key
    return "linux"


def font_families(platform: str | None = None) -> list[str]:
    """The family list in order of preference: PREFERRED_FAMILIES, the system's own
    face(s), then (off Windows) SHARED_FALLBACKS -- each name once."""
    key = _system_key(platform or sys.platform)
    fallbacks = [] if key == "win32" else SHARED_FALLBACKS
    out: list[str] = []
    for name in [*PREFERRED_FAMILIES, *_SYSTEM_FAMILIES[key], *fallbacks]:
        if name not in out:
            out.append(name)
    return out


def font_style(platform: str | None = None) -> tuple[str, str]:
    """(weight, Qt style name) of the body text: ("light", "Semilight") on Windows,
    ("normal", "") elsewhere -- and ("normal", "") whenever PREFERRED_FAMILIES is set,
    since a style name the preferred face lacks would make Qt skip it."""
    if PREFERRED_FAMILIES:
        return _DEFAULT_STYLE
    return _SYSTEM_STYLES.get(_system_key(platform or sys.platform), _DEFAULT_STYLE)
