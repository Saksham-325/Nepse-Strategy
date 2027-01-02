"""Patch old /stock/<symbol>/ chart stuck on Loading.

Cause: it loaded Lightweight Charts only from unpkg CDN; if CDN fails
the whole script dies and status stays "Loading chart...". Use the
local static copy shipped with pro charts, CDN as fallback, and show
a real error instead of eternal Loading. Idempotent.
"""
import re
from pathlib import Path

P = Path("market/templates/market/stock.html")
CDN = '<script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>'
LOCAL = ('{% load static %}\n'
         '<script src="{% static \'market/lightweight-charts.standalone.production.js\' %}" '
         'onerror="this.onerror=null;this.src=\'https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js\'"></script>')


def patch(text):
    if CDN in text:
        text = text.replace(CDN, LOCAL)
    if "Chart library failed to load" not in text:
        text = text.replace(
            '    const chart = LightweightCharts.createChart',
            '    if (typeof LightweightCharts === "undefined") {\n'
            '        statusElement.textContent = "Chart library failed to load. Hard refresh (Ctrl+Shift+R).";\n'
            '        throw new Error("LightweightCharts missing");\n'
            '    }\n'
            '    const chart = LightweightCharts.createChart', 1)
    if "Could not load chart:" not in text:
        text = re.sub(r'const response = await fetch\(',
                      'let response; try { response = await fetch(', text, count=1)
        text = re.sub(r'const data = await response\.json\(\);',
                      'if (!response.ok) throw new Error("HTTP " + response.status);'
                      ' const data = await response.json();', text, count=1)
        text = re.sub(r'(`Showing \$\{candles\.length\}[^`]*`;)',
                      r'\1 } catch (e) { statusElement.textContent = '
                      r'"Could not load chart: " + e.message; }', text, count=1)
    # Guard missing indicator arrays
    text = text.replace('data.indicators.ema20', '(data.indicators||{}).ema20 || []')
    text = text.replace('data.indicators.ema50', '(data.indicators||{}).ema50 || []')
    text = text.replace('data.indicators.ema200', '(data.indicators||{}).ema200 || []')
    text = text.replace('data.indicators.supertrend', '((data.indicators||{}).supertrend || [])')
    return text


if __name__ == "__main__":
    if not P.exists():
        print("stock.html not found, skipped")
    else:
        old = P.read_text(encoding="utf-8")
        new = patch(old)
        if new != old:
            P.write_text(new, encoding="utf-8")
            print("stock.html: local chart library + error handling patched")
        else:
            print("stock.html: already patched")
