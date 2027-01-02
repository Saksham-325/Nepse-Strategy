"""Remove ALL professional-chart changes, restore original Charts page.

- Removes pro_charts routes + import from market/urls.py (they shadowed
  the original charts routes).
- Deletes pro chart files.
- Verifies original charts route still exists; warns if not.
Safe to run twice.
"""
import re
from pathlib import Path

URLS = Path("market/urls.py")
PRO_FILES = [
    "market/pro_charts.py",
    "market/pro_charts_views.py",
    "market/test_pro_charts.py",
    "market/templates/market/pro_charts.html",
    "market/static/market/lightweight-charts.standalone.production.js",
    "wire_pro_charts.py",
]

def clean_urls(text):
    lines = text.splitlines(keepends=True)
    kept = []
    removed = 0
    for line in lines:
        if "pro_charts_views" in line or "pro_chart" in line or "pro_footprint" in line:
            removed += 1
            continue
        kept.append(line)
    return "".join(kept), removed

if __name__ == "__main__":
    if not URLS.exists():
        raise SystemExit("market/urls.py not found - run inside nepse_lab")
    old = URLS.read_text(encoding="utf-8")
    new, removed = clean_urls(old)
    if new != old:
        URLS.write_text(new, encoding="utf-8")
    print(f"urls.py: removed {removed} professional-chart line(s)")
    for f in PRO_FILES:
        p = Path(f)
        if p.exists():
            p.unlink()
            print(f"deleted {f}")
    text = URLS.read_text(encoding="utf-8")
    if "pro_charts" in text:
        print("WARNING: pro_charts still in urls.py - check manually")
    if re.search(r'path\("charts/', text):
        print("OK: original charts route found - original Charts page restored")
    else:
        print("WARNING: no original charts route found in urls.py")
        print("Run: git diff market/urls.py  and check your original route")
