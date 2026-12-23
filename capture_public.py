"""Public-publisher screenshot guardrails. No private RASD code or credentials.

This is a visual-content heuristic, not proof that a page's claims are true.
"""
from __future__ import annotations

import json

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from PIL import Image, ImageStat, UnidentifiedImageError

# Only reviewed public news publishers used in this test-only worker.
APPROVED_PUBLISHERS = {
    "gomhuriaonline.com": frozenset({"almessa.gomhuriaonline.com"}),
    "elbalad.news": frozenset({"www.elbalad.news"}),
    "vetogate.com": frozenset({"www.vetogate.com"}),
    "youm7.com": frozenset({"www.youm7.com", "m.youm7.com"}),
    "dailynewsegypt.com": frozenset({"dailynewsegypt.com", "www.dailynewsegypt.com"}),
    "egyptindependent.com": frozenset({"www.egyptindependent.com"}),
    "egyptianstreets.com": frozenset({"egyptianstreets.com"}),
    "skynewsarabia.com": frozenset({"www.skynewsarabia.com"}),
    "inp.edu.eg": frozenset({"inp.edu.eg"}),
    "hapijournal.com": frozenset({"hapijournal.com", "www.hapijournal.com"}),
    "alnaharegypt.com": frozenset({"www.alnaharegypt.com", "alnaharegypt.com"}),
    "elwatannews.com": frozenset({"elwatannews.com", "www.elwatannews.com"}),
    "almasryalyoum.com": frozenset({"almasryalyoum.com", "www.almasryalyoum.com"}),
    "shorouknews.com": frozenset({"www.shorouknews.com"}),
    "alborsaanews.com": frozenset({"alborsaanews.com", "www.alborsaanews.com"}),
    "masrawy.com": frozenset({"www.masrawy.com", "masrawy.com"}),
    "aawsat.com": frozenset({"aawsat.com"}),
    "cnn.com": frozenset({"arabic.cnn.com"}),
    "bbc.com": frozenset({"www.bbc.com"}),
    "bbc.co.uk": frozenset({"www.bbc.co.uk"}),
    "aljazeera.net": frozenset({"www.aljazeera.net"}),
    "aljazeera.com": frozenset({"www.aljazeera.com"}),
    "khaleejtimes.com": frozenset({"www.khaleejtimes.com"}),
    "theguardian.com": frozenset({"www.theguardian.com"}),
    "npr.org": frozenset({"www.npr.org"}),
    "un.org": frozenset({"news.un.org"}),
    "cnbc.com": frozenset({"www.cnbc.com"}),
    "techcrunch.com": frozenset({"techcrunch.com"}),
    "arstechnica.com": frozenset({"arstechnica.com"}),
    "huggingface.co": frozenset({"huggingface.co"}),
    "arxiv.org": frozenset({"arxiv.org"}),
    "amwalalghad.com": frozenset({"amwalalghad.com", "www.amwalalghad.com"}),
    "technologyreview.com": frozenset({"www.technologyreview.com"}),
    "theverge.com": frozenset({"www.theverge.com"}),
    # Owner-approved 2026-12-14 for Google News discovery: established
    # Egyptian outlets. twaslnews, egyptbanks, bankygate, yalla.business and
    # fintechgate stay unapproved until the owner reviews them.
    "mubasher.info": frozenset({"mubasher.info", "www.mubasher.info"}),
    # Al-Masaa is Akhbar El Yom's evening paper and publishes on its own
    # subdomain. The owner approved it on 2026-12-23 as the same publisher, so
    # its items stop being held as an unapproved host.
    "akhbarelyom.com": frozenset({"akhbarelyom.com", "www.akhbarelyom.com",
                                  "m.akhbarelyom.com",
                                  "almsaey.akhbarelyom.com"}),
    "almalnews.com": frozenset({"almalnews.com", "www.almalnews.com"}),
    "albawabhnews.com": frozenset({"albawabhnews.com", "www.albawabhnews.com"}),
    "mobtada.com": frozenset({"mobtada.com", "www.mobtada.com"}),
    # Owner delegated the outlet decision on 2026-12-22 ("شوف أي مواقع وحطها"):
    # Egyptian outlets that carry Ministry of Planning news and can be captured.
    # Aggregators, foreign ministries' outlets and blocked hosts stay out.
    "ahram.org.eg": frozenset({"gate.ahram.org.eg", "www.ahram.org.eg"}),
    "maspero.eg": frozenset({"www.maspero.eg", "maspero.eg"}),
    "rosaelyoussef.com": frozenset({"www.rosaelyoussef.com", "rosaelyoussef.com"}),
    "cairo24.com": frozenset({"www.cairo24.com", "cairo24.com"}),
    "sis.gov.eg": frozenset({"sis.gov.eg", "www.sis.gov.eg"}),
    "parlmany.com": frozenset({"www.parlmany.com", "parlmany.com"}),
    "mwq3masr.com": frozenset({"mwq3masr.com", "www.mwq3masr.com"}),
    "elghad.news": frozenset({"elghad.news", "www.elghad.news"}),
    "arabfinance.com": frozenset({"www.arabfinance.com", "arabfinance.com"}),
    "alboslanews.com": frozenset({"alboslanews.com", "www.alboslanews.com",
                                  "m.alboslanews.com"}),
    "egyptbanks.info": frozenset({"egyptbanks.info", "www.egyptbanks.info"}),
    "fintechgate.net": frozenset({"www.fintechgate.net", "fintechgate.net"}),
}
# An official Ministry programme may be named without the word "planning".
# These exact topics preserve the narrow ministry brief and exclude generic economy news.
MINISTRY_TOPIC_NAMES = (
    "وزارة التخطيط", "وزير التخطيط", "وزيرة التخطيط",
    "التخطيط والتنمية الاقتصادية", "معهد التخطيط القومي",
    "Ministry of Planning", "Planning Ministry",
    "البرنامج الوطني للتحول الاقتصادي",
    "السردية الوطنية للتنمية الاقتصادية",
    "المبادرة الوطنية للمشروعات الخضراء الذكية",
    "المراجعة الوطنية الطوعية لمصر",
    "تقرير مصر الوطني الطوعي",
    "المنظومة المتكاملة للتخطيط التنموي",
    "الخطة الاستثمارية للدولة",
    "National Planning Institute",
    "Ministry of Planning and Economic Development",
    "Egyptian Ministry of Planning",
)


def _owner_topic_terms() -> tuple:
    """The owner-approved topic terms, read from the reviewed config.

    Owner approval 2026-12-14 widened the brief beyond the ministry phrases:
    the same keyword groups that admit an RSS item must also be able to prove
    the captured publisher page is the article that matched. Reading the one
    reviewed list keeps admission and evidence on the same terms and stops
    the two from drifting apart.
    """
    try:
        data = json.loads((Path(__file__).resolve().parent
                           / "sources_newsroom_active.json").read_text(encoding="utf-8"))
        terms = tuple(str(x) for x in (data.get("keywords") or ())
                      if isinstance(x, str) and x.strip())
    except (OSError, ValueError):
        return ()
    return terms


PLANNING_TOPIC_NAMES = tuple(dict.fromkeys(
    MINISTRY_TOPIC_NAMES + (_owner_topic_terms() or ())))


def is_planning_publisher_page(title: str, body: str) -> bool:
    """Match only the owner's saved official planning terms on a publisher page."""
    if not isinstance(title, str) or not isinstance(body, str):
        return False
    from monitor import _ministry_term_present
    return _ministry_term_present(title + " " + body, list(PLANNING_TOPIC_NAMES))


CHALLENGE_WORDS = (
    "verify you are human", "just a moment...", "checking your browser",
    "captcha", "access denied",
)


def classify_publisher_http_status(status: int | None) -> str:
    """A fixed diagnostic code only: no raw response bodies or website text."""
    if status is None:
        return "publisher_no_http_response"
    if status in (401, 403):
        return "publisher_access_refused"
    if status == 404 or status == 410:
        return "publisher_article_unavailable"
    if status == 429:
        return "publisher_rate_limited"
    if 500 <= status <= 599:
        return "publisher_server_error"
    return "publisher_http_failure"


def approved_publisher_for_host(host: str) -> str | None:
    """Reviewed publisher profile that owns this exact host, or None."""
    if not isinstance(host, str) or not host:
        return None
    for publisher, hosts in APPROVED_PUBLISHERS.items():
        if host in hosts:
            return publisher
    return None


def allowed_url(url: str, publisher: str, *, asset: bool = False) -> bool:
    """Disallow IPs, unrelated origins, non-TLS schemes and unusual ports."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (publisher not in APPROVED_PUBLISHERS
                or parsed.scheme != "https"
                or parsed.port not in (None, 443)
                or parsed.username or parsed.password):
            return False
        if asset:
            return host == publisher or host.endswith("." + publisher)
        return host in APPROVED_PUBLISHERS[publisher]
    except (ValueError, TypeError, AttributeError):
        return False


def suspicious_flat_lead_media(photo: Image.Image) -> bool:
    """Conservative fail-closed clue for an unloaded giant publisher photo.

    Genuine live evidence showed a uniformly grey 1200x900 publisher-page
    hero occupying the main central left article area, while the headline
    and ads kept the *whole* screenshot visually nonblank. Browser img
    load-state checks can miss CSS/lazy/background placeholders.
    This is a heuristic HOLD, never proof of deliberate publisher failure;
    it neither edits screenshot pixels nor substitutes any photo.
    """
    width, height = photo.size
    if width < 900 or height < 700:
        return False
    lead = photo.convert("RGB").crop((
        int(width * 0.05), int(height * 0.42),
        int(width * 0.63), int(height * 0.78),
    ))
    lead.thumbnail((160, 100))
    stats = ImageStat.Stat(lead)
    means, deviations = stats.mean, stats.stddev
    return (230 <= min(means) and max(means) <= 252
            and max(means) - min(means) <= 2.8
            and max(deviations) <= 2.4)


def suspicious_flat_massa_original_lead(photo: Image.Image) -> bool:
    """Reject the measured 17-Nov missing-hero Al-Massa original-page frame.

    Scope is enforced by the caller: ONLY a reviewed gomhuriaonline.com
    article. Not a substitute image, not an OCR claim and not used on other
    publishers. A full-width, genuine article image should vary in this main
    region, unlike the captured 246-grey missing publisher photo.
    """
    width, height = photo.size
    if width < 900 or height < 700:
        return False
    region = photo.convert("RGB").crop((
        int(width * 0.37), int(height * 0.43),
        int(width * 0.95), int(height * 0.82),
    ))
    region.thumbnail((160, 100))
    stats = ImageStat.Stat(region)
    return (233 <= min(stats.mean) and max(stats.mean) <= 252
            and max(stats.mean) - min(stats.mean) <= 3.0
            and max(stats.stddev) <= 3.2)


def image_quality(path: Path, *, publisher: str | None = None) -> dict:
    """Detect near-blank browser frames without OCR or external AI."""
    try:
        with Image.open(path) as photo:
            if photo.width < 600 or photo.height < 400:
                return {"accepted": False, "reason": "too_small_dimensions"}
            gray = photo.convert("L").resize((240, 180))
            stddev = ImageStat.Stat(gray).stddev[0]
            hist = gray.histogram()
            dark_fraction = sum(hist[:180]) / (240 * 180)
            valid = stddev >= 12.0 and dark_fraction >= 0.01
            flat_lead = suspicious_flat_lead_media(photo) if valid else False
            # In the genuine 17-Nov daily Word, the Al-Massa original page
            # had a valid heading, sidebar and advertisement, but its large
            # central publisher image was an unloaded flat grey placeholder.
            # The legacy LEFT crop mixes a lively sidebar with that hero, so
            # it never caught the defective screenshot. This RIGHT/MAIN
            # region applies ONLY to the approved Al-Massa publisher.
            massa_empty = (valid and publisher == "gomhuriaonline.com"
                           and suspicious_flat_massa_original_lead(photo))
            reason = ("blank_or_low_content" if not valid else
                      "suspicious_flat_original_lead_media" if flat_lead else
                      "unloaded_massa_article_lead_media" if massa_empty else "ok")
            return {"accepted": valid and not flat_lead and not massa_empty,
                    "reason": reason,
                    "luminance_stddev": round(stddev, 2),
                    "dark_fraction": round(dark_fraction, 4)}
    except (OSError, ValueError, UnidentifiedImageError):
        return {"accepted": False, "reason": "invalid_image"}


def accept_staged_image(staged: Path, destination: Path, *,
                        publisher: str | None = None) -> dict:
    """Commit a newly captured JPEG only after passing all visual checks.

    Validation errors never overwrite an existing screenshot at destination.
    Staging files are caller-owned and may be discarded on failure.
    """
    try:
        size = staged.stat().st_size
    except OSError:
        return {"ok": False, "reason": "invalid_image"}
    # JPEG byte count is NOT equivalent to readable content. Legitimate
    # sparse publisher originals can compress below 8 KB, particularly
    # text-first articles. Keep a 3 KB transport floor, then validate
    # dimensions, contrast, image-load evidence and original H1 separately.
    # A publisher refusal/blank media remains HOLD regardless of file size.
    if size < 3000:
        return {"ok": False, "reason": "screenshot_too_small"}
    quality = image_quality(staged, publisher=publisher)
    if not quality["accepted"]:
        return {"ok": False, "reason": "visual_qa_" + quality["reason"],
                "quality": quality}
    raw = staged.read_bytes()
    if not raw.startswith(bytes((0xFF, 0xD8))):
        return {"ok": False, "reason": "invalid_jpeg_signature"}
    staged.replace(destination)
    return {"ok": True, "reason": "accepted",
            "image": destination.name, "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(), "quality": quality}


def normalized_headline(value: str) -> str:
    """Typography only; never truncate or discard substantive words or digits."""
    import re
    from monitor import _matchable_arabic
    if not isinstance(value,str):
        return ""
    return " ".join(re.sub(r"[^\w]+", " ", _matchable_arabic(value)).split())


def original_headline_matches(expected, actual):
    first, second = normalized_headline(expected), normalized_headline(actual)
    return len(first.split()) >= 3 and len(first) >= 14 and first == second


def full_headline_in_page_title(expected, actual):
    import re
    first, second = normalized_headline(expected), normalized_headline(actual)
    return (len(first.split()) >= 3 and len(first) >= 14 and
            bool(re.search(r"(?<!\w)" + re.escape(first) + r"(?!\w)", second)))


def original_headline_h1_index(page_title: str, page_body: str,
                               headings: list[str]) -> int | None:
    """Locate the one publisher H1 that belongs to the actual article.

    Some newspaper layouts put an unrelated sidebar H1 before the story.
    Require a substantive heading whose full words occur in BOTH the
    unmodified original page title and body. Ambiguous/missing = HOLD.
    """
    import re
    from monitor import _matchable_arabic

    if (not isinstance(page_title, str) or
            not isinstance(page_body, str) or not isinstance(headings, list)):
        return None

    def normalized_words(value: str) -> list[str]:
        normalized = _matchable_arabic(value)
        return re.sub(r"[^\w]+", " ", normalized).split()

    title = " ".join(normalized_words(page_title))
    body = " ".join(normalized_words(page_body))
    matches = []
    for index, heading in enumerate(headings):
        if not isinstance(heading, str) or len(heading.strip()) < 18:
            continue
        words = normalized_words(heading)
        if len(words) < 4:
            continue
        full = " ".join(words)
        pattern = r"(?<!\w)" + re.escape(full) + r"(?!\w)"
        if re.search(pattern, title) and re.search(pattern, body):
            matches.append(index)
    return matches[0] if len(matches) == 1 else None


def alborsa_original_heading_index(url, body, headings, evidence):
    """The publisher's SEO title can differ from its full visible article H1.
    Require exactly one H1, one NewsArticle headline, exact original OG URL
    and the full heading inside the unchanged original page body.
    """
    if (not isinstance(evidence,dict) or evidence.get("og_urls") != [url]
            or not isinstance(headings,list) or len(headings)!=1
            or not isinstance(evidence.get("headlines"),list)
            or len(evidence["headlines"])!=1):
        return None
    if (original_headline_matches(headings[0],evidence["headlines"][0])
            and full_headline_in_page_title(headings[0],body)):
        return 0
    return None


def headline_visible_in_viewport(box: dict | None, viewport: dict | None) -> bool:
    """Visual frame must contain real, readable publisher headline geometry."""
    try:
        if not box or not viewport:
            return False
        width, height = viewport["width"], viewport["height"]
        return (900 <= width <= 1500 and height >= 700 and
                0 <= box["x"] and box["x"] + box["width"] <= width + 8 and
                55 <= box["y"] <= min(460, height - 200) and
                box["width"] >= 320 and box["height"] >= 16)
    except (KeyError, ValueError, TypeError):
        return False



def visible_article_image_missing(rows: list[dict]) -> bool:
    """Never accept a prominent publisher article photo that did not load.

    The browser supplies geometry and native image load state from the
    untouched original page. This is not a substitute photo or a bypass.
    Missing images outside the screenshot viewport are irrelevant.
    """
    if not isinstance(rows, list):
        return True
    for row in rows:
        if (not isinstance(row, dict) or
                type(row.get("visible")) is not bool or
                type(row.get("loaded")) is not bool):
            return True
        if row["visible"] and not row["loaded"]:
            return True
    return False


def original_article_images_loaded(page) -> bool:
    """Give visible first-party lazy photos ONE short chance to finish loading.

    Browser request allowlists, no redirects and original-page image checks
    remain unchanged. Never use a substitute image or ignore a failed load.
    """
    state_script = """() => {
        const imgs = document.querySelectorAll(
            'article img, .entry-content img, .post-content img, .article-content img');
        return Array.from(imgs).map(img => {
            const r = img.getBoundingClientRect();
            const style = getComputedStyle(img);
            const visible = r.width >= 300 && r.height >= 150 &&
                r.bottom > 0 && r.top < innerHeight &&
                r.right > 0 && r.left < innerWidth &&
                style.visibility !== 'hidden' && style.display !== 'none';
            return {visible: visible,
                    loaded: img.complete && img.naturalWidth >= 80};
        });
    }"""
    if not visible_article_image_missing(page.evaluate(state_script)):
        return True
    # A single bounded wait on the SAME approved publisher page. Any error
    # propagates to the existing fail-closed capture exception handling.
    page.wait_for_timeout(1000)
    return not visible_article_image_missing(page.evaluate(state_script))


def capture_verified_original_frame(page, publisher: str, destination: Path,
                                    *, requested_url: str, headline) -> dict:
    """Bounded TWO frames of the SAME original article, never substitute media.

    A publisher sometimes paints a grey skeleton before its own original
    hero loads. Allow ONE passive wait and recapture of the very same page
    after native image load state succeeds. On any page navigation, missing
    H1, unchanged skeleton or third-party access error: HOLD.
    """
    if not allowed_url(requested_url, publisher):
        return {"ok": False, "reason": "publisher_not_approved"}
    if page.url != requested_url:
        return {"ok": False, "reason": "redirect_outside_publisher"}
    retryable = {
        "visual_qa_suspicious_flat_original_lead_media",
        "visual_qa_unloaded_massa_article_lead_media",
        "screenshot_too_small",
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".rasd-capture-",dir=destination.parent) as temp:
        staged=Path(temp)/"candidate.jpg"
        for attempt in range(2):
            if page.url != requested_url:
                return {"ok": False, "reason": "redirect_outside_publisher"}
            if not headline_visible_in_viewport(
                    headline.bounding_box(),page.viewport_size):
                return {"ok": False, "reason": "original_headline_out_of_frame"}
            page.screenshot(path=str(staged),type="jpeg",
                            quality=85,full_page=False,timeout=15000)
            result=accept_staged_image(staged,destination,publisher=publisher)
            if result["ok"] or attempt==1 or result["reason"] not in retryable:
                return result
            # Same browser page, no forced reload, no stealth, no consent
            # manipulation, and no rewriting publisher HTML or images.
            page.wait_for_timeout(1400)
            if not original_article_images_loaded(page):
                return {"ok": False,"reason":"original_article_image_not_loaded"}
    return {"ok": False,"reason":"invalid_image"}


def capture_publisher(url: str, publisher: str, destination: Path,
                      timeout_ms: int = 26000, *, date_only=False) -> dict:
    """Capture only a publicly published article within an approved publisher."""
    if publisher=="youm7.com":
        if not date_only:
            return {"ok":False,"reason":"publisher_not_approved"}
        from youm7_original_listing import original_url
        try:
            if original_url(url)!=url:
                raise ValueError("noncanonical")
        except ValueError:
            return {"ok":False,"reason":"publisher_not_approved"}
    if not allowed_url(url, publisher):
        return {"ok": False, "reason": "publisher_not_approved"}
    destination = Path(destination)
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                context = browser.new_context(
                    viewport={"width": 1200, "height": 900}, locale="ar-EG",
                    device_scale_factor=1, accept_downloads=False,
                    service_workers="block", ignore_https_errors=False)
                context.route("**/*", lambda route: (
                    route.continue_() if allowed_url(route.request.url, publisher, asset=True)
                    else route.abort()))
                page = context.new_page()
                response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                if response is None or not 200 <= response.status < 400:
                    return {"ok": False, "reason": classify_publisher_http_status(
                        None if response is None else response.status)}
                if not allowed_url(page.url, publisher):
                    return {"ok": False, "reason": "redirect_outside_publisher"}
                title = page.title()
                body = page.locator("body").inner_text(timeout=10000).strip()
                if len(body) < 180 or any(word in body[:1800].lower() for word in CHALLENGE_WORDS):
                    return {"ok": False, "reason": "page_content_unavailable"}
                if not is_planning_publisher_page(title, body):
                    return {"ok": False, "reason": "not_a_planning_article"}
                # Scroll the ORIGINAL publisher page so its genuine H1
                # and article lead, not a large ad masthead, fill the
                # screenshot. Never alter DOM text, source or access rights.
                headings = page.locator("h1")
                if not headings.count():
                    return {"ok": False, "reason": "missing_original_headline"}
                all_headings = headings.all_inner_texts()
                matched_index = original_headline_h1_index(title, body, all_headings)
                heading_basis = "browser_title"
                if matched_index is None and publisher=="alborsaanews.com":
                    evidence = page.evaluate("""() => {
                        const og_urls=[...document.querySelectorAll('meta[property="og:url"]')].map(e=>e.content);
                        const headlines=[];
                        for (const e of document.querySelectorAll('script[type="application/ld+json"]')) {
                            try {
                                const x=JSON.parse(e.textContent.replace(/[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff\u200b]/g," "));
                                if (x && x['@type']==='NewsArticle') headlines.push(x.headline || '');
                            } catch (_) {}
                        }
                        return {og_urls,headlines};
                    }""")
                    matched_index=alborsa_original_heading_index(url,body,all_headings,evidence)
                    heading_basis="alborsa_original_h1_newsarticle_og_url"
                if matched_index is None:
                    return {"ok": False, "reason": "original_headline_not_in_article"}
                headline = headings.nth(matched_index)
                headline.scroll_into_view_if_needed(timeout=4000)
                headline.evaluate(
                    """element => window.scrollTo(
                        0, Math.max(0, window.scrollY +
                           element.getBoundingClientRect().top - 120)
                    )""")
                # Lazy article media gets a bounded opportunity to load
                # from the already-approved publisher origin. No outside CDN,
                # retry of a 401/403, DOM alteration or generated replacement.
                page.wait_for_timeout(1600)
                # Reposition this same authenticated heading after late reflow.
                headline.evaluate(
                    """element => window.scrollTo(0,
                       Math.max(0, window.scrollY +
                       element.getBoundingClientRect().top - 120))""")
                page.wait_for_timeout(250)
                if not headline_visible_in_viewport(
                        headline.bounding_box(), page.viewport_size):
                    return {"ok": False, "reason": "original_headline_out_of_frame"}
                if not original_article_images_loaded(page):
                    return {"ok": False, "reason": "original_article_image_not_loaded"}
                original_heading = headline.inner_text(timeout=4000).strip()
                accepted = capture_verified_original_frame(
                    page,publisher,destination,
                    requested_url=url,headline=headline)
                if not accepted["ok"]:
                    return accepted
                if not original_headline_matches(original_heading, headline.inner_text(timeout=4000)):
                    return {"ok": False, "reason": "title_mismatch"}
                date_evidence = None
                if publisher == "elbalad.news":
                    # Scoped to the observed publisher template. Collect only
                    # original explicit fields, never a guessed offset.
                    date_evidence = page.evaluate("""() => {
                        const meta = Array.from(document.querySelectorAll(
                            'meta[property="article:published_time"]')).map(e => e.content);
                        const ld = [];
                        for (const e of document.querySelectorAll('script[type="application/ld+json"]')) {
                            try {
                                const x = JSON.parse(e.textContent.replace(/[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff\u200b]/g," "));
                                if (x && x['@type'] === 'NewsArticle') ld.push(x.datePublished || '');
                            } catch (_) {}
                        }
                        return {meta, ld,
                            canonical: [...document.querySelectorAll('link[rel="canonical"]')].map(e => e.href),
                            visible: [...document.querySelectorAll('time')].filter(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible').map(e => e.innerText.trim())};
                    }""")
                date_only_evidence = None
                if date_only:
                    if publisher not in {"vetogate.com","youm7.com"}:
                        return {"ok":False,"reason":"publisher_not_approved"}
                    date_only_evidence=page.evaluate("""() => {
                        const meta=[...document.querySelectorAll('meta[property="article:published_time"]')].map(e=>e.content);
                        const canonical=[...document.querySelectorAll('link[rel="canonical"]')].map(e=>e.href);
                        const og_urls=[...document.querySelectorAll('meta[property="og:url"]')].map(e=>e.content);
                        const ld=[];
                        for (const el of document.querySelectorAll('script[type="application/ld+json"]')) {
                            try {
                                const x=JSON.parse(el.textContent.replace(/[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff\u200b]/g," "));
                                if (x && x['@type']==='NewsArticle' && x.mainEntityOfPage &&
                                    new URL(x.mainEntityOfPage['@id'],location.href).href===location.href) ld.push(x.datePublished || '');
                            } catch (_) {}
                        }
                        return {meta,canonical,og_urls,ld};
                    }""")
                    if page.url!=url or not original_headline_matches(original_heading,headline.inner_text(timeout=4000)):
                        return {"ok":False,"reason":"source_identity_mismatch"}
                return {**accepted, "actual_url": page.url,
                        "title": title[:600], "original_headline": original_heading,
                        "heading_basis":heading_basis,
                        "publication_date_evidence": date_evidence,
                        **({"date_only_evidence":date_only_evidence} if date_only else {}),
                        "http_status": response.status}
            finally:
                browser.close()
    except Exception as exc:
        # Only fresh, fully validated files are promoted to destination.
        return {"ok": False, "reason": type(exc).__name__}
