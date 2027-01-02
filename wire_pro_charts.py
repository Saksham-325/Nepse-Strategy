"""Wire Professional Charts idempotently; repair half-wired urls.py.

Inserts new /charts/ routes BEFORE existing charts routes so clicking
Charts opens the NEPSE index chart directly. Dashboard/Market/Premium/
All Stocks/News routes are untouched.
"""
import re
from pathlib import Path

URLS = Path("market/urls.py")
ROUTES = [
    '    path("charts/", pro_charts_views.pro_charts_page, name="pro_charts"),\n',
    '    path("charts/<path:symbol>/", pro_charts_views.pro_charts_page, name="pro_chart_detail"),\n',
    '    path("api/pro-chart/<path:symbol>/", pro_charts_views.pro_chart_api, name="pro_chart_api"),\n',
    '    path("api/pro-chart-symbols/", pro_charts_views.pro_chart_symbols_api, name="pro_chart_symbols_api"),\n',
    '    path("api/pro-footprint/<path:symbol>/", pro_charts_views.pro_footprint_api, name="pro_footprint_api"),\n',
]


def wire(text):
    if "pro_charts_views" not in text:
        m = re.search(r"^from \. import .*$", text, re.M)
        if m:
            text = text[:m.end()] + "\nfrom . import pro_charts_views" + text[m.end():]
        else:
            text = "from . import pro_charts_views\n" + text
    missing = [r for r in ROUTES if r.strip().split('"')[1] not in text
               or "pro_charts_views" not in text.split(r.strip().split('"')[1])[1][:80]]
    # Simpler exact check per route line
    missing = [r for r in ROUTES if r.strip() not in text]
    if missing:
        anchor = re.search(r'^[ \t]*path\("charts/', text, re.M)
        if anchor:
            text = text[:anchor.start()] + "".join(missing) + text[anchor.start():]
        else:
            m = re.search(r"urlpatterns\s*=\s*\[\n", text)
            if not m:
                raise SystemExit("urlpatterns not found in market/urls.py")
            text = text[:m.end()] + "".join(missing) + text[m.end():]
    return text


if __name__ == "__main__":
    old = URLS.read_text(encoding="utf-8")
    new = wire(old)
    if new != old:
        URLS.write_text(new, encoding="utf-8")
        print("urls.py: professional charts wired (NEPSE index default)")
    else:
        print("urls.py: already wired")
