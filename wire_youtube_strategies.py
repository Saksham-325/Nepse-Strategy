"""Idempotent wiring: URL routes + nav link for Strategy Signals.
Run from nepse_lab: python wire_youtube_strategies.py
Checks list route and detail route SEPARATELY and repairs half-wired
urls.py (e.g. list route present, detail route missing -> NoReverseMatch).
Only adds lines; never removes existing code."""
import pathlib
import re
import sys

IMPORT_LINE = ("from .youtube_strategies_views import "
               "strategy_signal_detail, strategy_signals")
ROUTE_LINE = '    path("strategy-signals/", strategy_signals, name="strategy_signals"),'
DETAIL_ROUTE_LINE = ('    path("strategy-signals/<slug:slug>/", '
                     'strategy_signal_detail, name="strategy_signal_detail"),')

urls = pathlib.Path("market/urls.py")
if not urls.exists():
    sys.exit("ERROR: market/urls.py not found. Run from nepse_lab folder.")
text = urls.read_text(encoding="utf-8")
changed = []

def has_import(name):
    return bool(re.search(
        r"from\s+\.youtube_strategies_views\s+import\s+[^)]*\b" + name + r"\b",
        text, re.S))

# 1) Import both views.
if not (has_import("strategy_signals") and has_import("strategy_signal_detail")):
    if re.search(r"from\s+\.youtube_strategies_views\s+import\s+[^\n]*", text):
        text = re.sub(r"from\s+\.youtube_strategies_views\s+import\s+[^\n]*",
                      IMPORT_LINE, text, count=1)
        changed.append("import updated (both views)")
    else:
        lines = text.splitlines()
        insert_at, depth = 0, 0
        for i, line in enumerate(lines):
            if depth > 0:
                depth += line.count("(") - line.count(")")
                if depth <= 0:
                    insert_at = i + 1
                continue
            if re.match(r"^(from|import)\s", line):
                depth = line.count("(") - line.count(")")
                if depth <= 0:
                    insert_at = i + 1
            elif insert_at and line.strip() and not line.startswith((" ", "\t", "#")):
                break
        lines.insert(insert_at, IMPORT_LINE)
        text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        changed.append("import added")

def has_route(name):
    # A real path(...) entry carrying this exact name, any quote style.
    return bool(re.search(
        r"path\(\s*['\"][^'\"]*['\"]\s*,[^)]*name\s*=\s*['\"]" + name + r"['\"]",
        text))

def insert_route(line):
    global text
    # Prefer right after any existing strategy-signals route line.
    m = re.search(r"^[ \t]*path\(\s*['\"]strategy-signals/[^'\"]*['\"][^\n]*\n",
                  text, re.M)
    if m:
        text = text[:m.end()] + line + "\n" + text[m.end():]
        return
    m = re.search(r"urlpatterns\s*\+?=\s*\[\n?", text)
    if m:
        text = text[:m.end()] + line + "\n" + text[m.end():]
        return
    text = text.rstrip() + "\nurlpatterns = [\n" + line + "\n]\n"

# 2) List route and detail route checked separately.
if not has_route("strategy_signals"):
    insert_route(ROUTE_LINE)
    changed.append("list route added")
if not has_route("strategy_signal_detail"):
    insert_route(DETAIL_ROUTE_LINE)
    changed.append("detail route added")

# 3) Verify before writing success.
missing = [n for n in ("strategy_signals", "strategy_signal_detail")
           if not has_route(n)]
if missing:
    sys.exit("ERROR: could not wire route(s): " + ", ".join(missing))

if changed:
    urls.write_text(text, encoding="utf-8")
    print("urls.py: " + ", ".join(changed))
else:
    print("urls.py: already wired (list + detail routes verified)")

base = pathlib.Path("market/templates/market/base.html")
if base.exists():
    html = base.read_text(encoding="utf-8")
    if "/strategy-signals/" not in html and "strategy_signals" not in html:
        link = '<a href="/strategy-signals/">Strategy Signals</a>'
        for anchor in ("Daily Footprint</a>", "All Stocks</a>",
                       "News & Events</a>", "Dashboard</a>"):
            if anchor in html:
                html = html.replace(anchor, anchor + link, 1)
                break
        else:
            html = html.replace("</nav>", link + "</nav>", 1)
        base.write_text(html, encoding="utf-8")
        print("base.html: Strategy Signals nav link added")
    else:
        print("base.html: already wired")
else:
    print("base.html not found; page still works at /strategy-signals/")
print("Done. Restart server (Ctrl+C, runserver again), open /strategy-signals/ "
      "and click a strategy name.")
