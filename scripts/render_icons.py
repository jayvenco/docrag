"""Render the SVG logo to PNG icons (favicon, PWA, Unraid, README logo). Dev-only helper."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SVG = (ROOT / "app/static/img/logo.svg").read_text()
TARGETS = {
    "app/static/img/favicon.png": 64,
    "app/static/pwa/icon-192.png": 192,
    "app/static/pwa/icon-512.png": 512,
    "unraid/icon.png": 512,
    "docs/logo.png": 256,
}

with sync_playwright() as p:
    browser = p.chromium.launch(channel=sys.argv[1] if len(sys.argv) > 1 else None)
    page = browser.new_page()
    for rel, size in TARGETS.items():
        page.set_viewport_size({"width": size, "height": size})
        svg = SVG.replace("<svg ", f"<svg width={size} height={size} ", 1)
        page.set_content(f"<html><body style='margin:0;background:transparent'>"
                         f"<div style='width:{size}px;height:{size}px'>{svg}</div></body></html>")
        out = ROOT / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out), omit_background=True, clip={"x": 0, "y": 0, "width": size, "height": size})
        print("wrote", rel)
    browser.close()
