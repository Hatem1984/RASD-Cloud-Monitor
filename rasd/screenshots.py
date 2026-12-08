"""Capture real public webpages; no article thumbnails substituted as screenshots."""
from __future__ import annotations
import shutil
from pathlib import Path
from urllib.parse import urlsplit
from .core import safe_url, publisher_url
from .security import approved_publisher_asset
from .visual_check import assess_image

BLOCKED_MARKERS = (
    'checking your browser before accessing', 'just a moment...',
    'verify you are human', 'access denied', 'captcha',
)

def _launch(p):
    """Use runner Chromium, or Playwright's explicitly installed bundled browser."""
    binary = shutil.which('chromium') or shutil.which('google-chrome')
    kw = {'headless': True, 'args': ['--no-sandbox', '--disable-dev-shm-usage']}
    if binary:
        kw['executable_path'] = binary
    return p.chromium.launch(**kw)

def _safe_request(route, article_url):
    """Deny unrelated external hosts, non-TLS loads, and unusual ports."""
    if approved_publisher_asset(article_url, route.request.url):
        route.continue_()
    else:
        route.abort()

def capture(url: str, dest: Path, timeout_ms=18000):
    """Render and screenshot a real publisher page as JPEG.

    Aggregator URLs cannot be accepted as evidence of an original publisher page.
    Returns (success, coded_reason) without secrets or tracebacks.
    """
    if not safe_url(url):
        return False, 'unsafe_url'
    if urlsplit(url).hostname in {'news.google.com', 'google.com'}:
        return False, 'aggregator_link_unresolved'
    if not publisher_url(url):
        return False, 'untrusted_publisher'
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, 'playwright_unavailable'
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as p:
            browser = _launch(p)
            try:
                context = browser.new_context(viewport={'width': 1200, 'height': 900},
                                              device_scale_factor=1, locale='ar-EG',
                                              service_workers='block', accept_downloads=False)
                context.route('**/*', lambda route: _safe_request(route, url))
                page = context.new_page()
                response = page.goto(url, wait_until='domcontentloaded', timeout=timeout_ms)
                if response is None or response.status >= 400:
                    return False, f'http_{response.status if response else "no_response"}'
                if not safe_url(page.url):
                    return False, 'unsafe_redirect'
                if urlsplit(page.url).hostname in {'news.google.com', 'google.com'}:
                    return False, 'aggregator_redirect'
                if not publisher_url(page.url):
                    return False, 'untrusted_redirect'
                body = page.locator('body').inner_text(timeout=5000).strip()
                if len(body) < 80 or any(marker in body.lower() for marker in BLOCKED_MARKERS):
                    return False, 'not_article_or_challenge'
                page.screenshot(path=str(dest), type='jpeg', quality=78,
                                full_page=False, timeout=12000)
                if dest.stat().st_size < 5000:
                    dest.unlink(missing_ok=True)
                    return False, 'screenshot_too_small'
                quality = assess_image(dest)
                if not quality['accepted']:
                    dest.unlink(missing_ok=True)
                    return False, 'screenshot_' + quality['reason']
                return True, 'ok'
            finally:
                browser.close()
    except Exception as exc:
        return False, type(exc).__name__

def offline_browser_smoke(dest: Path):
    """Render a synthetic local HTML page and check the actual Chromium output."""
    from playwright.sync_api import sync_playwright
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = _launch(p)
        try:
            page = browser.new_page(viewport={'width': 1000, 'height': 640})
            page.set_content('''<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
              <title>RASD LOCAL FIXTURE</title><style>
              body {background:#142233;color:#fff;font-family:Arial,sans-serif;padding:50px}
              h1 {font-size:44px;color:#ffd27a}</style></head><body>
              <h1>RASD — اختبار المتصفح المحلي</h1>
              <p>هذه صفحة اختبار اصطناعية، وليست خبرًا ولا لقطة من موقع إخباري.</p>
              </body></html>''', wait_until='load')
            page.screenshot(path=str(dest), type='png')
            raw = dest.read_bytes()
            if not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw) < 5000:
                raise RuntimeError('Browser screenshot is missing or invalid')
            return {'ok': True, 'bytes': len(raw), 'type': 'synthetic_local_browser_fixture',
                    'path': str(dest)}
        finally:
            browser.close()
