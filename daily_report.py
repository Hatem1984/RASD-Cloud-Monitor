"""RASD daily read-only Arabic Word preview of validated original RSS headlines.

Manual cloud report only. Never sends Gmail, reads private credentials or
mutates persistent state. RSS headline coverage is not comprehensive news coverage.
"""
from __future__ import annotations

import argparse
import html
import json
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from gate11_runner import candidate_from_feed
from monitor import inspect, read_feed

COVERAGE_LABELS = {
    "HEALTHY": "أخبار موثقة بالصور من المصادر المتاحة",
    "SOURCE_LIMITED": "تغطية جزئية مع مواد غير مستوفية",
    "ORIGINAL_IMAGE_HOLD_NO_VERIFIED_DELIVERY": "لا أخبار جديدة مستوفية؛ توجد مواد معلقة",
    "SOURCE_LIMITED_NO_VERIFIED_NEW_DELIVERY": "لا تسليم جديد؛ بعض المصادر غير متاحة",
    "NO_VERIFIED_NEW_DELIVERY": "لا أخبار جديدة مستوفية للتسليم",
    "CONSOLIDATED_PREVIOUSLY_SENT_ORIGINALS": "أخبار سبق تسليمها بصورها الأصلية",
    "NO_ACCEPTED_VERIFIED_NEWS": "لا أخبار مصورة مسلّمة في هذه الفترة",
    "PREVIOUSLY_ACCEPTED_NEWS_IMAGE_HOLD": "أخبار سبق تسليمها؛ إعادة صورها متعذرة",
}
HOLD_REASON_LABELS = {
    "original_publication_date_conflict_hold": "تعارض توقيت النشر بين قناة الناشر وصفحة الخبر",
    "publisher_access_refused": "صفحة الناشر ترفض الوصول الآلي",
    "not_a_planning_article": "لم يتأكد ارتباط صفحة الناشر بموضوع التخطيط",
    "page_content_unavailable": "محتوى صفحة الناشر غير متاح للتحقق",
    "original_article_image_not_loaded": "صورة الخبر الأصلية لم تُحمّل",
    "publisher_rate_limited": "الناشر حدّد عدد محاولات الوصول",
    "publisher_article_unavailable": "صفحة الخبر الأصلية غير متاحة",
    "publisher_no_http_response": "تعذّر اتصال صفحة الناشر",
    "publisher_server_error": "خطأ بخادم موقع الناشر",
    "source_identity_mismatch": "تعذّر تأكيد تطابق هوية الناشر والرابط",
    "title_mismatch": "عنوان الصفحة لا يطابق عنوان الخبر في المصدر",
    "missing_original_headline": "العنوان الأصلي غير ظاهر",
    "original_headline_out_of_frame": "العنوان غير ظاهر داخل الصورة",
    "original_headline_not_in_article": "تعذّر إثبات العنوان داخل متن الصفحة",
    "other": "تعذّر التحقق الفني من الصورة الأصلية",
}


CAIRO = ZoneInfo("Africa/Cairo")
WINDOW_HOURS = 24
MAX_ARTICLES = 15
MAX_PREVIEW_ARTICLES = 20  # Preview-only; strict daily email cap stays 15.
ARABIC_MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)
SOURCE_LABELS = {
    "Al Massa native news RSS": "المساء",
    "Al Nahar Egypt native news RSS": "النهار",
    "Sada El Balad native news RSS": "صدى البلد",
    "Veto native news RSS": "فيتو",
    "Daily News Egypt native RSS": "ديلي نيوز إيجيبت",
    "Egypt Independent native RSS": "إيجيبت إندبندنت",
    "Enterprise Egypt native RSS": "إنتربرايز مصر",
    "Egyptian Streets native RSS": "إيجيبشن ستريتس",
    "Sky News Arabia native RSS": "سكاي نيوز عربية",
    "National Planning Institute native RSS": "معهد التخطيط القومي",
    "Hapi native news RSS": "جريدة حابي",
    "Al Masry Al Youm native news RSS": "المصري اليوم",
    "Al Shorouk native Economy RSS": "بوابة الشروق",
    "Alborsa native Egyptian Economy RSS": "جريدة البورصة",
    "Masrawy native Egypt news RSS": "مصراوي",
}
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def editorial_caution(headline: str, excerpt: str = "") -> str:
    """Article-conditioned analytical reading, without unsupported outcomes.

    Signal classification uses the publisher's OWN RSS title and excerpt.
    Potential implications are labelled as scenarios and necessary evidence.
    No claim of enacted laws, spending, completed works or causal impact.
    """
    text = (headline + " " + excerpt).casefold()
    if "يشيد" in headline:
        return ("التغطية تنقل تقييمًا أو تصريحًا إيجابيًا عن مؤشرات اقتصادية؛ "
                "الدلالة المحتملة مشروطة بتعريف المؤشر وفترة القياس. "
                "المتابعة: مراجعة البيانات الرسمية ومقارنتها بالخط الأساسي؛ "
                "التصريح لا يثبت نجاح سياسة اقتصادية بذاته.")
    if "صندوق" in headline or "تمويل" in headline:
        return ("الدلالة المحتملة: مناقشة أداة تمويل محتملة؛ "
                "البحث أو الإعلان لا يثبت إنشاء الصندوق أو اعتماد المخصصات "
                "أو صرفها بالفعل. المتابعة: القرار الرسمي والجهة المنفذة "
                "وشروط التمويل وتوقيت الإتاحة.")
    if any(term in text for term in ("الدين", "اقتراض", "سداد")):
        return ("الدلالة المحتملة: يرتبط الخبر بتركيبة التمويل أو إدارة الالتزامات؛ "
                "تقييم أثره يحتاج أرقام الدين، آجال الاستحقاق، وتكلفة التمويل. "
                "المتابعة: مقارنة التصريح ببيانات الموازنة والجهات الرسمية؛ "
                "الخبر وحده لا يثبت خفض المديونية أو توقيع تمويل.")
    if any(term in text for term in ("استثمار", "المشروعات", "الاستثمارات", "المستثمر")):
        return ("الدلالة المحتملة: يتناول مناخ الاستثمار أو خطط المشروعات؛ "
                "قد يؤثر التنفيذ مستقبلًا في تدفقات الاستثمار والفرص المتاحة. "
                "المتابعة: تاريخ القرار والجهة المنفذة والمخصصات ومؤشرات التنفيذ؛ "
                "مجرد الإعلان لا يثبت بدء المشروع أو تحقيق عائد.")
    if any(term in text for term in ("تشريع", "قانون", "إصلاحات", "لائحة")):
        return ("الدلالة المحتملة: يتعلق بإطار تنظيمي قد يؤثر على بيئة الأعمال. "
                "المتابعة: تحديد ما إذا كان مقترحًا أم تشريعًا صادرًا، "
                "والمواد التنفيذية وتاريخ النفاذ؛ لا نفترض إقرار قانون من تصريح.")
    if any(term in text for term in ("مؤشرات", "نمو", "تضخم", "صادرات")):
        return ("الدلالة المحتملة: مؤشرات اقتصادية واتجاه يحتاج تفسيرًا بالبيانات. "
                "المتابعة: فترة القياس، المصدر الإحصائي، خط الأساس، "
                "والمقارنة بالأشهر السابقة؛ التصريح ليس قياسًا مستقلًا.")
    return ("الدلالة المحتملة: تصريح أو اجتماع يرتبط بعمل جهة التخطيط. "
            "المتابعة: التحقق من صدور قرارات تنفيذية منشورة، وتحديد "
            "مسؤوليات التنفيذ والمواعيد القابلة للقياس؛ "
            "ذكر المبادرة صحفيًا لا يثبت إقرارها أو تنفيذها بالفعل.")


def cairo_display_time(moment: datetime) -> str:
    """Human-readable fully Arabic dates avoid RTL reordering of ISO/EEST text."""
    local = moment.astimezone(CAIRO)
    value = (f"{local.day} {ARABIC_MONTHS[local.month - 1]} {local.year}"
             f"، الساعة {local.hour:02}:{local.minute:02} بتوقيت القاهرة")
    return value.translate(ARABIC_DIGITS)


def gather(config: dict, *, fetch=read_feed, now: datetime | None = None,
           start_cairo: datetime | None = None,
           max_articles: int = MAX_ARTICLES) -> dict:
    """Collect verified RSS headlines, optionally within an exact Cairo-day window.

    A 20-item cap is permitted for the PUBLIC preview only. Production proof
    builders continue calling with the original 15-item default.
    """
    checked = datetime.now(timezone.utc) if now is None else now
    if checked.tzinfo is None or checked.utcoffset() is None:
        raise ValueError("naive_report_clock_forbidden")
    checked = checked.astimezone(timezone.utc)
    if type(max_articles) is not int or not 1 <= max_articles <= MAX_PREVIEW_ARTICLES:
        raise ValueError("report_article_limit_invalid")
    if start_cairo is None:
        since = checked - timedelta(hours=WINDOW_HOURS)
    else:
        if start_cairo.tzinfo is None or start_cairo.utcoffset() is None:
            raise ValueError("naive_pilot_start_forbidden")
        local_start = start_cairo.astimezone(CAIRO)
        local_end = checked.astimezone(CAIRO)
        since = local_start.astimezone(timezone.utc)
        if (local_start.date() != local_end.date() or since > checked or
                since < checked - timedelta(hours=WINDOW_HOURS)):
            raise ValueError("pilot_window_must_be_today_and_within_24h")
    # Collect enough validated candidates from BOTH sources before sorting.
    # monitor.inspect defaults to 15 for lightweight probes, which may
    # otherwise hide fresh stories from the second publisher.
    observed = inspect(config, fetch=fetch, now=checked, article_limit=200)
    articles = []
    for original in observed["matched_public_articles"]:
        article = candidate_from_feed(original, config, checked)
        if article is None:
            continue
        stamp = parsedate_to_datetime(article["published"]).astimezone(timezone.utc)
        # Reports never represent future-dated RSS items as recent published news.
        if not since <= stamp <= checked:
            continue
        articles.append({
            "id": article["id"],
            "headline": article["headline"],
            "publisher_excerpt": article.get("publisher_excerpt", ""),
            "source": article["source"],
            "url": article["url"],
            "published_at_cairo": stamp.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M %Z"),
            "published_display_cairo": cairo_display_time(stamp),
            "_published_utc": stamp,
            **({"published":article["published"]} if article["publisher"]=="elbalad.news" else {}),
        })
    articles.sort(key=lambda x: x["_published_utc"], reverse=True)
    unique = {}
    for article in articles:
        unique.setdefault(article["id"], article)  # Same URL is one article.
    articles = list(unique.values())
    total_window_articles = len(articles)
    articles = articles[:max_articles]
    for article in articles:
        del article["_published_utc"]
    sources = [{
        "feed_id": item["feed_id"],
        "status": item["status"],
        "verified_links": item["verified_links"],
        "headline_matches": item["headline_matches"],
        "error_type": item.get("error") if item["status"] != "ok" else None,
    } for item in observed["sources"]]
    coverage = "DEGRADED" if any(s["status"] != "ok" for s in sources) else "HEALTHY"
    return {
        "title": "رصد | التقرير الإخباري اليومي",
        "window_start_cairo": since.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M %Z"),
        "window_end_cairo": checked.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M %Z"),
        "display_window_start": cairo_display_time(since),
        "display_window_end": cairo_display_time(checked),
        "coverage": coverage,
        "verified_links": observed["public_verified_publisher_links"],
        "rss_matches": observed["planning_headline_matches"],
        "window_article_count": total_window_articles,
        "article_limit": max_articles,
        "truncated": total_window_articles > max_articles,
        "articles": articles,
        "sources": sources,
        "limitations": (
            f"النتائج مبنية على عناوين قنوات RSS الأصلية لعدد {len(config['feeds'])} من المصادر المعتمدة في هذه التجربة فقط. "
            "قد تتأخر القنوات أو تغفل أخباراً؛ هذه ليست تغطية إعلامية شاملة. "
            f"الحد الأقصى للعرض {max_articles} مادة مطابقة، ولا يتم اختلاق أخبار عند عدم وجود نتائج. "
            "التغطيات التحريرية المتعددة قد تتعلق بحدث واحد؛ تصنيف الأحداث المستقلة يحتاج مراجعة تحريرية."
        ),
        "email_sent": False,
        "scheduler_enabled": False,
        "private_state_used": False,
    }


def _rtl(paragraph):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_pr = paragraph._p.get_or_add_pPr()
    bidi = OxmlElement("w:bidi")
    bidi.set(qn("w:val"), "1")
    p_pr.append(bidi)


def _word_hyperlink(paragraph, url, label="فتح الخبر في موقع الناشر"):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    prop = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "086A80")
    prop.append(color)
    run.append(prop)
    text = OxmlElement("w:t")
    text.text = label
    run.append(text)
    link.append(run)
    paragraph._p.append(link)


SOURCE_ARABIC_NAMES = {"hapi": "جريدة حابي", "almasryalyoum": "المصري اليوم",
                        "shorouk": "بوابة الشروق", "alborsa": "جريدة البورصة", "masrawy": "مصراوي", "almessa": "المساء", "elbalad": "صدى البلد", "vetogate": "فيتو", "dailynewsegypt": "ديلي نيوز إيجيبت", "egyptindependent": "إيجيبت إندبندنت", "enterpriseam": "إنتربرايز مصر", "egyptianstreets": "إيجيبشن ستريتس", "skynewsarabia": "سكاي نيوز عربية", "inp_official": "معهد التخطيط القومي",
    "alnaharegypt": "النهار",
    "aawsat": "الشرق الأوسط",
    "cnnarabic": "CNN بالعربية",
    "bbcarabic": "بي بي سي عربي",
    "aljazeera_ar": "الجزيرة نت",
    "un_news": "أخبار الأمم المتحدة",
    "amwalalghad": "أموال الغد",
    "gnews_planning_minister": "بحث جوجل: وزير التخطيط",
    "gnews_planning_ministry": "بحث جوجل: وزارة التخطيط",
    "gnews_planning_institute": "بحث جوجل: معهد التخطيط القومي",
    "gnews_planning_minister_f": "بحث جوجل: وزيرة التخطيط"
}

# Only outlets whose own short Arabic name is certain appear here. Anything
# else is named by its feed id, because a guessed name is worse than a slug.
# The map is display-only: it changes no monitoring, counting or status.

# Plain Arabic for the failure codes that reach the daily source clause.
# Anything else says only that the source could not be reached.
SOURCE_REASON_AR = {
    "rss_xml_malformed": "خلل في صيغة RSS من جهة الناشر",
    "rss_supplement_coverage_hold": "تعذّر إثبات تغطية المصدر الإضافي",
    "rss_supplement_identity_conflict": "تعارض في هوية خبر المصدر الإضافي",
    "masry_supplement_scope_hold": "نطاق المصدر الإضافي غير مطابق",
    "http_429": "حد الطلبات من جهة الناشر",
    "network_timeout": "انقطاع في الاتصال",
    "rss_original_item_identity_unverifiable": "تعذّر التحقق من هوية الخبر",
    "publisher_access_refused": "رفض الناشر الوصول",
}
EXCUSED_LEAD = ("فيه مصادر بتفشل في ساعات متقطعة، والاسم والعدد بيظهرا"
                " في التقرير اليومي.")
# Codes that mean WE held the source, not that the publisher broke. The primary
# feed was readable; what failed is the coverage proof we require on top of it.
# These must never be reported as a source that went down.
HOLD_SOURCE_CODES = frozenset({
    "rss_supplement_coverage_hold",
    "rss_supplement_identity_conflict",
    "masry_supplement_scope_hold",
})
HOLD_LEAD = "أوقفناها نحن اليوم:"


def is_hold(info: dict) -> bool:
    """True when every code behind a source's misses is a hold we chose."""
    codes = info.get("codes") or []
    return bool(codes) and all(code in HOLD_SOURCE_CODES for code in codes)


def source_health_line(feed_id: str, info: dict) -> str:
    """One source, named, with how many of the day's runs it missed."""
    name = SOURCE_ARABIC_NAMES.get(feed_id, feed_id)
    reasons = "، ".join(SOURCE_REASON_AR.get(code, "تعذّر الوصول")
                        for code in (info.get("codes") or []))
    if is_hold(info):
        # We held it; the publisher did not break. The fact that the primary
        # feed was readable travels in the line, not in the header, and the
        # reason codes are our own so they are not repeated as a cause.
        return ("%s: لم نُثبت تغطية الملحق في %s من %s ساعة،"
                " والمصدر الأساسي كان متاحًا"
                % (name, info.get("missed", 0), info.get("runs", 0)))
    else:
        line = ("%s: تعذّر الوصول في %s من %s ساعة"
                % (name, info.get("missed", 0), info.get("runs", 0)))
    return line + (" (" + reasons + ")" if reasons else "")


def render_source_health(doc, report: dict) -> None:
    """Say plainly which sources missed runs, and whether it was a blip."""
    note = report.get("source_health") or {}
    if not isinstance(note, dict) or not note:
        return
    holds = [(feed, info) for feed, info in sorted(note.items())
             if isinstance(info, dict) and is_hold(info)]
    faults = [(feed, info) for feed, info in sorted(note.items())
              if isinstance(info, dict) and not is_hold(info)]
    holes = [(feed, info) for feed, info in faults if info.get("hole")]
    blips = [(feed, info) for feed, info in faults if not info.get("hole")]
    if holes:
        head = doc.add_paragraph()
        _rtl(head)
        head.add_run("مصادر فقدت تغطية اليوم").bold = True
        for feed, info in holes:
            line = doc.add_paragraph()
            _rtl(line)
            line.add_run(source_health_line(feed, info))
    if holds:
        head = doc.add_paragraph()
        _rtl(head)
        head.add_run(HOLD_LEAD).bold = True
        for feed, info in holds:
            line = doc.add_paragraph()
            _rtl(line)
            line.add_run(source_health_line(feed, info))
    if blips:
        head = doc.add_paragraph()
        _rtl(head)
        head.add_run(EXCUSED_LEAD).bold = True
        for feed, info in blips:
            line = doc.add_paragraph()
            _rtl(line)
            line.add_run(source_health_line(feed, info))


def render_docx(report: dict, destination: Path) -> None:
    # The 22:00 report reuses verified original JPEGs from Sent, and adopts
    # the owner's 1-Nov ministry reference: navy/gold cover, source summary,
    # then two-column original-page screenshot cards. Other Word paths keep
    # their existing evidence layout and delivery constraints.
    if report.get("ministry_media_grid") is True:
        from rasd_ministry_visual_layout import (
            render_ministry_visual_word, render_ministry_no_accepted_word)
        if report.get("coverage") == "NO_ACCEPTED_VERIFIED_NEWS":
            render_ministry_no_accepted_word(report, destination)
        else:
            render_ministry_visual_word(report, destination)
        return
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from PIL import Image

    doc = Document()
    section = doc.sections[0]
    if any(row.get("evidence_image_path") for row in report.get("articles", [])):
        # Two-source original-photo bulletins formerly leaked the 2-line
        # methodological note to an almost empty third page. Tighter but
        # still comfortably printable margins preserve exact JPEG bytes.
        section.top_margin = Inches(0.52)
        section.bottom_margin = Inches(0.50)
        section.left_margin = Inches(0.67)
        section.right_margin = Inches(0.67)
        compact_evidence = True
    else:
        section.top_margin = Inches(0.7)
        section.bottom_margin = Inches(0.65)
        section.left_margin = Inches(0.85)
        section.right_margin = Inches(0.85)
        compact_evidence = False
    styles = doc.styles
    styles["Normal"].font.name = "DejaVu Sans"
    styles["Normal"].font.size = Pt(9.5 if compact_evidence else 10)
    styles["Normal"].font.color.rgb = RGBColor(36, 52, 69)
    styles["Title"].font.name = "DejaVu Sans"
    styles["Title"].font.size = Pt(14 if compact_evidence else 14.5)
    styles["Title"].font.color.rgb = RGBColor(8, 106, 128)

    p = doc.add_paragraph(style="Title")
    _rtl(p)
    p.add_run(report["title"])
    p = doc.add_paragraph()
    _rtl(p)
    p.add_run("الفترة: " + report["display_window_start"] + " إلى " + report["display_window_end"])
    p = doc.add_paragraph()
    _rtl(p)
    coverage = report["coverage"]
    if coverage == "CONSOLIDATED_PREVIOUSLY_SENT_ORIGINALS":
        count_label = "روابط الأخبار المسلّمة"
        article_label = "أخبار مجمّعة من التسليم السابق"
    else:
        count_label = "روابط RSS التي أمكن فحصها"
        article_label = "أخبار مصورة مستوفية"
    p.add_run(
        "الحالة: " + COVERAGE_LABELS.get(coverage, coverage) +
        " | " + count_label + ": " + str(report["verified_links"]) +
        " | " + article_label + ": " + str(len(report["articles"]))
    )

    if report.get("preview_only"):
        notice = doc.add_paragraph()
        _rtl(notice)
        notice.add_run(
            "بروفة / مسودة فقط — لا تحتوي صورًا موثقة لصفحات الناشرين، "
            "ولا يجوز اعتبارها التقرير النهائي أو إثبات اكتمال الرصد."
        ).bold = True
        audit = doc.add_paragraph()
        _rtl(audit)
        audit.add_run(
            "المواد المطابقة داخل الفترة: " + str(report["window_article_count"]) +
            " | المعروض: " + str(len(report["articles"])) +
            " | هل تم الاختصار؟ " + ("نعم" if report["truncated"] else "لا") +
            " | الأحداث المستقلة: غير محددة آليًا"
        )
        counts = {}
        for row in report["articles"]:
            name = SOURCE_LABELS.get(row["source"], row["source"])
            counts[name] = counts.get(name, 0) + 1
        distribution = doc.add_paragraph()
        _rtl(distribution)
        distribution.add_run(
            "توزيع المواد حسب المصدر: " +
            ("؛ ".join(f"{name}: {count}" for name, count in counts.items())
             if counts else "لا توجد مواد مطابقة")
        )
    header = doc.add_paragraph()
    _rtl(header)
    header.add_run("الأخبار المطابقة").bold = True
    if not report["articles"]:
        no_items = doc.add_paragraph()
        _rtl(no_items)
        if report.get("coverage") == "ORIGINAL_IMAGE_HOLD_NO_VERIFIED_DELIVERY":
            no_items.add_run(
                "رُصدت مواد مطابقة لكنها معلّقة ولم تُرسل، لتعذّر إثبات"
                " صور صفحات الناشرين الأصلية. ستُفحص من جديد لاحقًا.")
        else:
            no_items.add_run("لم يُعثر على أخبار جديدة مطابقة في المصادر المتاحة خلال الفترة المحددة.")
    else:
        for index, article in enumerate(report["articles"], 1):
            p = doc.add_paragraph()
            _rtl(p)
            run = p.add_run(str(index) + ". " + article["headline"])
            run.bold = True
            p.paragraph_format.keep_with_next = True
            meta = doc.add_paragraph()
            _rtl(meta)
            meta.add_run("المصدر: " + SOURCE_LABELS.get(article["source"], article["source"]) +
                         " | النشر: " + article.get("published_display_cairo", article["published_at_cairo"]))
            meta.paragraph_format.keep_with_next = True
            link_paragraph = doc.add_paragraph()
            _rtl(link_paragraph)
            _word_hyperlink(link_paragraph, article["url"])
            link_paragraph.paragraph_format.keep_with_next = bool(article.get("publisher_excerpt"))
            if article.get("publisher_excerpt"):
                summary = doc.add_paragraph()
                _rtl(summary)
                summary.add_run("ملخص كما أورده الناشر في موجز RSS: ").bold = True
                summary.add_run(article["publisher_excerpt"])
            note = doc.add_paragraph()
            _rtl(note)
            note.add_run("تحليل تحريري مرتبط بموضوع الخبر: ").bold = True
            note.add_run(editorial_caution(
                article["headline"], article.get("publisher_excerpt", "")))
            if article.get("evidence_image_path"):
                evidence_note = doc.add_paragraph()
                _rtl(evidence_note)
                evidence_note.add_run("لقطة موثقة من صفحة الناشر الأصلية").italic = True
                # A genuine publisher full-page JPEG may be very tall. An
                # unconstrained 5.6-inch-wide image can exceed the printable
                # page height and become clipped in Word/LibreOffice. Preserve
                # aspect ratio and bound BOTH physical dimensions.
                with Image.open(article["evidence_image_path"]) as image:
                    width_px, height_px = image.size
                if width_px <= 0 or height_px <= 0:
                    raise ValueError("publisher_image_dimensions_invalid")
                aspect = height_px / width_px
                width_in = min(5.6, 6.2 / aspect)
                height_in = width_in * aspect
                doc.add_picture(
                    article["evidence_image_path"],
                    width=Inches(width_in), height=Inches(height_in))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    if report.get("scope_note"):
        paragraph = doc.add_paragraph()
        _rtl(paragraph)
        paragraph.add_run("نطاق التغطية: " + report["scope_note"]).bold = True
    held_candidates = report.get("held_candidates", [])
    if held_candidates:
        heading = doc.add_paragraph()
        _rtl(heading)
        heading.add_run(
            "مواد اكتُشفت لكنها معلّقة — لم تُعتمد ولم تُرسل كأخبار").bold = True
        for index, item in enumerate(held_candidates[:12], 1):
            p = doc.add_paragraph()
            _rtl(p)
            p.add_run(str(index) + ". " + item["headline"])
            details = doc.add_paragraph()
            _rtl(details)
            details.add_run(
                "المصدر: " + SOURCE_LABELS.get(item["source"], item["source"])
                + " | سبب التعليق: "
                + HOLD_REASON_LABELS.get(item["reason"], "تعذّر فحص الدليل الأصلي")
                + " [" + item["reason"] + "]"
                + " | تاريخ الناشر: " + item["published_display_cairo"])
            link_para = doc.add_paragraph()
            _rtl(link_para)
            _word_hyperlink(link_para, item["url"])
        if len(held_candidates) > 12:
            p = doc.add_paragraph()
            _rtl(p)
            p.add_run("مواد معلقة أخرى غير معروضة في هذا الملخص: "
                      + str(len(held_candidates) - 12))
    p = doc.add_paragraph()
    _rtl(p)
    p.add_run("حالة المصادر").bold = True
    # Keep all source statuses in a compact paragraph: this avoids
    # a near-empty third page without shrinking authentic screenshots.
    if report["sources"]:
        source_names = SOURCE_ARABIC_NAMES
        source_statuses = []
        for feed in report["sources"]:
            name = source_names.get(feed["feed_id"], feed["feed_id"])
            status = "متاح" if feed["status"] == "ok" else "تعذّر الوصول"
            count = str(feed["verified_links"])
            error = "، سبب: " + str(feed["error_type"]) if feed["error_type"] else ""
            source_statuses.append(f"{name}: {status} ({count} روابط{error})")
        p = doc.add_paragraph()
        _rtl(p)
        p.add_run(" | ".join(source_statuses))
    render_source_health(doc, report)
    p = doc.add_paragraph()
    _rtl(p)
    p.add_run("تنبيه منهجي: " + report["limitations"])
    if compact_evidence:
        for paragraph in doc.paragraphs:
            paragraph.paragraph_format.space_before = Pt(0)
            paragraph.paragraph_format.space_after = Pt(2)
            paragraph.paragraph_format.line_spacing = 1.02
        # Keep the final scope notice intact on one page, rather than
        # isolating a fragment or changing meaning for aesthetics.
        doc.paragraphs[-1].paragraph_format.keep_together = True
    doc.core_properties.title = report["title"]
    doc.core_properties.author = "RASD"
    destination.parent.mkdir(parents=True, exist_ok=True)
    doc.save(destination)


def render_html(report: dict) -> str:
    esc = lambda val: html.escape(str(val), quote=True)
    def article_html(article, i):
        evidence = article.get("evidence_image_base64")
        screenshot_html = (
            '<figure><img class="evidence" alt="Publisher article screenshot" src="data:image/jpeg;base64,' +
            evidence + '"><figcaption>لقطة موثقة من صفحة الناشر الأصلية</figcaption></figure>'
            if evidence else ""
        )
        return (
            '<section class="article"><h2>' + str(i) + ". " + esc(article["headline"]) +
            '</h2><p class="meta">' + esc(article["source"]) + " | " +
            esc(article["published_at_cairo"]) +
            '</p><p class="url"><a rel="noopener noreferrer" href="' +
            esc(article["url"]) + '">' + esc(article["url"]) + "</a></p>" +
            ('<p class="summary"><strong>ملخص موجز الناشر:</strong> ' +
             esc(article["publisher_excerpt"]) + '</p>' if article.get("publisher_excerpt") else "") +
            screenshot_html + "</section>"
        )
    articles = "".join(article_html(article, i)
                       for i, article in enumerate(report["articles"], 1))
    if not articles:
        articles = '<p class="empty">لم يُعثر على أخبار جديدة مطابقة خلال آخر 24 ساعة.</p>'
    sources = "".join(
        "<li>" + esc(s["feed_id"]) + ": " + esc(s["status"]) +
        " (" + esc(s["verified_links"]) + " رابط)" +
        (" - " + esc(s["error_type"]) if s["error_type"] else "") + "</li>"
        for s in report["sources"]
    )
    status = "تغطية متدهورة: أحد المصادر غير متاح" if report["coverage"] == "DEGRADED" else "المصادر المتاحة سليمة"
    return (
        '<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">'
        '<title>RASD Arabic daily report</title><style>'
        '@page{size:A4;margin:17mm 16mm;}'
        'html,body{margin:0;padding:0;background:white;color:#243445;}'
        'body{font-family:"DejaVu Sans","Noto Sans Arabic",sans-serif;font-size:12px;line-height:1.9;}'
        'header{border-bottom:3px solid #086a80;padding-bottom:12px;margin-bottom:18px;}'
        'h1{font-size:25px;color:#086a80;margin:0 0 8px;}'
        'h2{font-size:15px;color:#243445;line-height:1.6;margin:0 0 6px;}'
        '.meta{color:#536c7d;margin:0 0 4px;}'
        '.url{color:#086a80;font-size:9px;direction:ltr;text-align:left;overflow-wrap:anywhere;}'
        '.url a{color:inherit;text-decoration:underline;}'
        '.article{padding:10px 0;border-bottom:1px solid #dae7ec;break-inside:avoid;}'
        'figure{margin:12px 0 3px;text-align:center;break-inside:avoid;}'
        'img.evidence{display:block;max-width:100%;max-height:175mm;object-fit:contain;margin:auto;}'
        'figcaption{font-size:10px;color:#536c7d;margin-top:4px;}'
        '.badge{font-size:11px;color:#495f6b;}'
        '.empty{border:1px solid #cbdde3;border-radius:6px;padding:14px;}'
        'footer{border-top:1px solid #dae7ec;margin-top:22px;font-size:10px;color:#617582;}'
        '</style></head><body><header><h1>' + esc(report["title"]) +
        '</h1><div>' + esc(report["display_window_start"]) + " إلى " +
        esc(report["display_window_end"]) + '</div><div class="badge">' + esc(status) +
        " | روابط الناشرين: " + esc(report["verified_links"]) +
        " | الأخبار المدرجة: " + esc(len(report["articles"])) +
        "</div></header><main>" + articles +
        '<h2>حالة مصادر RSS</h2><ul>' + sources +
        '</ul></main><footer>' + esc(report["limitations"]) + '</footer></body></html>'
    )



def generate(config_path: Path, output_dir: Path, *, fetch=read_feed,
             now: datetime | None = None,
             start_cairo: datetime | None = None,
             max_articles: int = MAX_ARTICLES) -> dict:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    report = gather(config, fetch=fetch, now=now,
                    start_cairo=start_cairo, max_articles=max_articles)
    # Preview never claims to contain publisher-page screenshot evidence.
    # Only the strict cloud proof report may be treated as a final RASD report.
    report["title"] = "رصد | مسودة الفترة الصباحية — دون صور موثقة"
    report["preview_only"] = True
    stamp = report["window_end_cairo"][:10]
    docx = output_dir / ("RASD-Preview-" + stamp + ".docx")
    render_docx(report, docx)
    return {"mode": "manual_public_word_preview",
            "word_created": docx.is_file(),
            "preview_only": True,
            "articles": len(report["articles"]),
            "window_article_count": report["window_article_count"],
            "article_limit": report["article_limit"],
            "truncated": report["truncated"],
            "window_start_cairo": report["window_start_cairo"],
            "window_end_cairo": report["window_end_cairo"],
            "events_verified": None,
            "publisher_screenshots_verified": 0,
            "sources_healthy": sum(s["status"] == "ok" for s in report["sources"]),
            "sources_failed": sum(s["status"] != "ok" for s in report["sources"]),
            "coverage": report["coverage"],
            "email_sent": False,
            "scheduler_enabled": False,
            "private_state_used": False}

def main():
    parser = argparse.ArgumentParser(description="Generate source-backed Arabic Word preview (not final evidence)")
    parser.add_argument("--output-dir", type=Path, default=Path("report-output"))
    parser.add_argument("--start-cairo",
                        help="Exact Cairo-local start on today's date: YYYY-MM-DDTHH:MM")
    parser.add_argument("--max-articles", type=int, default=MAX_ARTICLES,
                        help="Public preview article cap, 1..20; default 15")
    args = parser.parse_args()
    try:
        start = (datetime.strptime(args.start_cairo, "%Y-%m-%dT%H:%M")
                 .replace(tzinfo=CAIRO) if args.start_cairo else None)
        result = generate(Path("sources.json"), args.output_dir,
                          start_cairo=start, max_articles=args.max_articles)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if result["coverage"] == "DEGRADED":
            print("::warning::RASD daily report source coverage DEGRADED", flush=True)
    except Exception:
        print("rasd_daily_report_failed_closed", flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
