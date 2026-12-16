"""Render the SVG logos to PNG icons (favicon, PWA, README logo, Unraid templates). Dev-only helper."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
LOGO = "app/static/img/logo.svg"
# output PNG -> (source SVG, size)
TARGETS = {
    "app/static/img/favicon.png": (LOGO, 64),
    "app/static/pwa/icon-192.png": (LOGO, 192),
    "app/static/pwa/icon-512.png": (LOGO, 512),
    "docs/logo.png": (LOGO, 256),
    "unraid/icon.png": ("unraid/icon.svg", 512),
    "unraid/icon-qdrant.png": ("unraid/icon-qdrant.svg", 512),
}

with sync_playwright() as p:
    browser = p.chromium.launch(channel=sys.argv[1] if len(sys.argv) > 1 else None)
    page = browser.new_page()
    for rel, (src, size) in TARGETS.items():
        page.set_viewport_size({"width": size, "height": size})
        svg = (ROOT / src).read_text().replace("<svg ", f"<svg width={size} height={size} ", 1)
        page.set_content(f"<html><body style='margin:0;background:transparent'>"
                         f"<div style='width:{size}px;height:{size}px'>{svg}</div></body></html>")
        out = ROOT / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out), omit_background=True, clip={"x": 0, "y": 0, "width": size, "height": size})
        print("wrote", rel)
    browser.close()
