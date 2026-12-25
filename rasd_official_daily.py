"""Original-page Ministry bulletin, independent of newsroom RSS.

Opt-in cloud-only daily official-source track. Original Ministry press releases
are NEVER relabeled as newspaper coverage. Chromium captures every included
page and SHA-256 verifies the corresponding Word media drawing. No credentials
or delivery ledger are consulted in proof mode.
"""
from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path

from cloud_proof_report import word_images_match_capture_digests
from daily_report import render_docx
from official_ministry_source import (
    _read_original, allowed_official_resource, canonical_official_article,
    discover_official_newslist,
)
from scheduled_rasd import MAX_BATCH, MAX_WORD_BYTES

APPROVED_WORDS = [
    "وزارة التخطيط", "وزير التخطيط", "وزيرة التخطيط",
    "التخطيط والتنمية الاقتصادية",
]


def compact_official_word(word: Path) -> None:
    """Keep the date-scoped one-story owner bulletin on one legible page.

    This only adjusts DOCX paragraph spacing and the page box. All original
    publisher JPEG bytes, hyperlinks, article text and trust evidence are
    preserved. SHA-to-Word validation is performed again by the caller.
    """
    from docx import Document
    from docx.shared import Inches, Pt

    document = Document(word)
    section = document.sections[0]
    section.top_margin = Inches(0.50)
    section.bottom_margin = Inches(0.50)
    section.left_margin = Inches(0.70)
    section.right_margin = Inches(0.70)
    document.styles["Normal"].font.size = Pt(9.5)
    document.styles["Title"].font.size = Pt(14)
    for paragraph in document.paragraphs:
        paragraph.paragraph_format.space_after = Pt(1.5)
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.line_spacing = 1.03
        if paragraph.style.name == "Title":
            paragraph.paragraph_format.keep_with_next = True
        if paragraph.text == "حالة المصادر":
            paragraph.paragraph_format.keep_with_next = True
        if paragraph.text.startswith("تنبيه منهجي"):
            paragraph.paragraph_format.keep_together = True
    document.save(word)


def build_official_daily(output: Path, *, target_date: date,
                         config_path: Path = Path("sources.json"),
                         browser_factory=None, time_budget_seconds=None) -> tuple[Path, list[dict]]:
    """Scan publisher's *actual* NewsList page 1, capture every same-day item.

    This is an honest official-source-limited bulletin, not an exhaustive
    newsroom crawler or all-history search. Any included evidence failure
    aborts, and no partial/invented JPEG or unverified file is retained.
    """
    if type(target_date) is not date:
        raise ValueError("official_invalid_cairo_date")
    if time_budget_seconds is not None and (type(time_budget_seconds) is not int
            or not 30 <= time_budget_seconds <= 120):
        raise ValueError("official_invalid_time_budget")
    deadline = (time.monotonic() + time_budget_seconds
                if time_budget_seconds is not None else None)
    def check_budget():
        if deadline is not None and time.monotonic() >= deadline:
            raise RuntimeError("official_time_budget_hold")
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    if cfg.get("keywords") != APPROVED_WORDS:
        raise ValueError("official_keywords_modified")
    output.mkdir(parents=True, exist_ok=True)
    if browser_factory is None:
        from playwright.sync_api import sync_playwright
        factory = sync_playwright
    else:
        factory = browser_factory
    accepted = []
    with factory() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            context = browser.new_context(
                viewport={"width": 1200, "height": 900}, locale="ar-EG",
                ignore_https_errors=False, accept_downloads=False,
                service_workers="block")
            context.route("**/*", lambda route: (
                route.continue_() if allowed_official_resource(route.request.url)
                else route.abort()))
            check_budget()
            current = discover_official_newslist(context.request, max_articles=35)
            check_budget()
            repeated = discover_official_newslist(context.request, max_articles=35)
            check_budget()
            if not current or current != repeated:
                raise RuntimeError("official_listing_changed_or_unavailable")
            page = context.new_page()
            for index, url in enumerate(current, 1):
                check_budget()
                if canonical_official_article(url) != url:
                    raise RuntimeError("official_untrusted_discovered_url")
                original = _read_original(
                    page, url, APPROVED_WORDS, target_date,
                    output / f"official-original-{index:02d}.jpg")
                check_budget()
                if (original.get("status") == "HOLD" and
                        original.get("reason") == "publisher_date_outside_target"):
                    try:
                        published = date.fromisoformat(original["published_date_cairo"])
                    except (KeyError, TypeError, ValueError):
                        raise RuntimeError("official_original_hold_publisher_date_missing") from None
                    if published >= target_date:
                        raise RuntimeError("official_original_hold_publisher_date_inconsistent")
                    continue  # Only proven older dates may be excluded.
                if original.get("status") != "verified":
                    allowed_capture_holds = {
                        "publisher_page_unavailable",
                        "publisher_redirect_changed_identity",
                        "missing_original_headline",
                        "publisher_date_missing",
                        "official_page_content_unavailable",
                        "saved_ministry_keywords_missing",
                        "original_headline_not_visible",
                        "original_headline_not_framed",
                        "original_page_unreadable_visual_qa",
                        "original_visible_capture_failed",
                    }
                    failure = original.get("reason", "")
                    if failure not in allowed_capture_holds:
                        failure = "other_original_proof"
                    raise RuntimeError("official_original_hold_" + failure)
                if original["published_date_cairo"] != target_date.isoformat():
                    raise RuntimeError("official_date_evidence_mismatch")
                accepted.append(original)
                if len(accepted) > MAX_BATCH:
                    raise RuntimeError("official_daily_exceeds_15_source_items")
        finally:
            browser.close()
    if not accepted:
        raise RuntimeError("official_no_verified_new_original_today")
    report = {
        "title": "رصد | البيان الصحفي الرسمي للوزارة — " + target_date.isoformat(),
        "display_window_start": target_date.isoformat() + " 00:00 القاهرة",
        "display_window_end": target_date.isoformat() + " 23:59 القاهرة",
        "coverage": "OFFICIAL_SOURCE_ONLY",
        "verified_links": len(accepted),
        "articles": [{
            "headline": r["headline"],
            "source": "وزارة التخطيط والتنمية الاقتصادية — الموقع الرسمي",
            "url": r["url"],
            "published_at_cairo": r["published_date_cairo"] + " (date only)",
            "published_display_cairo": r["published_date_cairo"] + " — بدون ساعة نشر موثقة",
            "evidence_image_path": r["image_path"],
        } for r in accepted],
        "sources": [{
            "feed_id": "mped-official-original-NewsList-page-1",
            "status": "ok", "verified_links": len(accepted),
            "error_type": None,
        }],
        "limitations": (
            "تقرير منفصل عن الموقع الرسمي للوزارة، وليس رصدًا صحفيًا"
            " للمواقع الإخبارية. نطاق الاكتشاف: الصفحة الأولى فقط من"
            " قائمة أخبار الوزارة الأصلية. التوقيت المتاح هو تاريخ"
            " نشر اليوم وليس ساعة الخبر. كل صورة أصلية من صفحة"
            " الوزارة ومطابقة لبصمة الصورة المضمنة في Word."
        ),
    }
    word = output / f"RASD-Official-Original-{target_date.isoformat()}.docx"
    render_docx(report, word)
    compact_official_word(word)
    proofs = [{"status": "verified", "sha256": r["sha256"]} for r in accepted]
    if not word_images_match_capture_digests(word, proofs):
        word.unlink(missing_ok=True)
        raise RuntimeError("official_daily_word_image_integrity_hold")
    if not 3000 <= word.stat().st_size <= MAX_WORD_BYTES:
        word.unlink(missing_ok=True)
        raise RuntimeError("official_daily_word_size_hold")
    return word, accepted
