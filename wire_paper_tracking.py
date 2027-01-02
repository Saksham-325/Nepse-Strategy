"""Idempotent wiring: URL + nav link for Paper Tracking page.
Run once from nepse_lab folder: python wire_paper_tracking.py
Only adds lines; never removes or rewrites existing code.
Repairs a half-wired urls.py (route present, import missing)."""
import pathlib
import re

IMPORT_LINE = "from .paper_tracking_views import paper_tracking"
ROUTE_LINE = '    path("paper-tracking/", paper_tracking, name="paper_tracking"),'

urls = pathlib.Path("market/urls.py")
text = urls.read_text(encoding="utf-8")
changed = []

# 1) Import: add if missing, whatever the existing import style is.
if not re.search(r"from\s+\.paper_tracking_views\s+import\s+.*\bpaper_tracking\b", text):
    lines = text.splitlines()
    insert_at = 0
    depth = 0
    # Insert after the last top-level import/from statement in the header
    # block, skipping over parenthesised multi-line imports.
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

# 2) Route: add if missing.
if "paper-tracking/" not in text:
    if "urlpatterns = [" in text:
        text = text.replace("urlpatterns = [",
                            "urlpatterns = [\n" + ROUTE_LINE, 1)
    else:
        text = text.rstrip() + "\nurlpatterns = [\n" + ROUTE_LINE + "\n]\n"
    changed.append("route added")

if changed:
    urls.write_text(text, encoding="utf-8")
    print("urls.py: " + ", ".join(changed))
else:
    print("urls.py: already wired")

base = pathlib.Path("market/templates/market/base.html")
if base.exists():
    html = base.read_text(encoding="utf-8")
    if "paper_tracking" not in html:
        link = '<a href="{% url \'paper_tracking\' %}">Paper Tracking</a>'
        for anchor in ("Daily Footprint</a>", "All Stocks</a>",
                       "News & Events</a>", "Dashboard</a>"):
            if anchor in html:
                html = html.replace(anchor, anchor + link, 1)
                break
        else:
            html = html.replace("</nav>", link + "</nav>", 1)
        base.write_text(html, encoding="utf-8")
        print("base.html: Paper Tracking nav link added")
    else:
        print("base.html: already wired")
else:
    print("base.html not found; add nav link manually: /paper-tracking/")
print("Done. Page: /paper-tracking/")
