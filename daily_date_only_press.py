"""Date-only verified original press, separate daily appendix. No transport.

Only reviewed Veto RSS and Youm7 first-party section/article URLs. Never assign an invented time.
Publisher metadata is read from the SAME page that produced original proof.
"""
from __future__ import annotations
import hashlib
import hmac
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from monitor import read_feed, article_id, _ministry_term_present
from daily_report import CAIRO, _word_hyperlink
from capture_public import capture_publisher, original_headline_matches
from delivery_bridge import reserve_entry, complete_entry, now_iso
from daily_official_section import _proofs
from rasd_ministry_visual_layout import _rtl, _run

FEED="https://www.vetogate.com/rss.aspx"
HOST="www.vetogate.com"
ACTIVATION=date(2026,12,4)
MAX_CANDIDATES=8
MAX_WORD_BYTES=8_000_000

def original_url(url):
    p=urlsplit(url)
    if p.netloc=="www.youm7.com":
        from youm7_original_listing import original_url as youm7_url
        return youm7_url(url)
    if (p.scheme!="https" or p.netloc!=HOST or p.query or p.fragment
            or not re.fullmatch(r"/[0-9]{5,10}",p.path)):
        raise ValueError("date_only_original_identity_hold")
    return url

def publisher_of(url):
    return "youm7.com" if urlsplit(url).netloc=="www.youm7.com" else "vetogate.com"

def source_of(url):
    return "اليوم السابع" if publisher_of(url)=="youm7.com" else "فيتو"

def verified_day(evidence, url):
    """Require two explicit original publication fields, same Cairo day.
    The clock disagreement is disclosed, never resolved by guessing.
    """
    if not isinstance(evidence,dict):
        raise ValueError("date_only_evidence_missing")
    if {original_url(x) for x in evidence.get("canonical",[])}!={url} or {original_url(x) for x in evidence.get("og_urls",[])}!={url}:
        raise ValueError("date_only_original_identity_hold")
    meta=evidence.get("meta",[])
    ld=evidence.get("ld",[])
    if not meta or not ld or len(meta)>5 or len(ld)>5:
        raise ValueError("date_only_evidence_missing")
    stamps=[]
    for raw in [*meta,*ld]:
        stamp=datetime.fromisoformat(raw.replace("Z","+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("date_only_evidence_unzoned")
        stamps.append(stamp.astimezone(CAIRO))
    days={s.date() for s in stamps}
    if len(days)!=1:
        raise ValueError("date_only_day_conflict")
    return next(iter(days))

def rss_candidates(raw, keywords):
    if len(raw)>1_500_000 or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("date_only_unsafe_feed")
    root=ET.fromstring(raw)
    if root.tag!="rss" or root.find("channel") is None:
        raise ValueError("date_only_invalid_feed")
    found={}
    seen={}
    for n in root.findall("./channel/item"):
        url=original_url((n.findtext("link") or "").strip())
        if publisher_of(url)!="vetogate.com":raise ValueError("date_only_rss_publisher_hold")
        title=" ".join((n.findtext("title") or "").split())
        if not title:
            raise ValueError("date_only_missing_title")
        if url in seen and seen[url]!=title:
            raise ValueError("date_only_duplicate_conflict")
        seen[url]=title
        if _ministry_term_present(title,keywords):
            found[url]=title
    return found

def validate_capture(url, title, result, path, target, now, *, preview=False):
    if not result.get("ok") or result.get("actual_url")!=url:
        raise ValueError("date_only_capture_hold")
    headline=result.get("original_headline","")
    if not headline or not original_headline_matches(title,headline):
        raise ValueError("date_only_title_hold")
    day=verified_day(result.get("date_only_evidence"),url)
    if day not in {target,target-timedelta(days=1)} or day>now.astimezone(CAIRO).date():
        raise ValueError("date_only_outside_days")
    if not preview and day<ACTIVATION:
        raise ValueError("date_only_before_activation")
    sha=result.get("sha256")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:
        raise ValueError("date_only_image_hold")
    return {"id":article_id(url),"url":url,"headline":headline,
            "source":source_of(url),"published_date_cairo":day.isoformat(),
            "publication_time_status":"UNVERIFIED_HOUR",
            "image_path":str(path),"sha256":sha}

def collect(config,state,output,target,now,*,fetch=read_feed,capture=capture_publisher,youm7_discover=None):
    if target<ACTIVATION:
        return [],"NOT_ACTIVE"
    if target!=now.astimezone(CAIRO).date():
        return [],"HOLD_TARGET_DAY"
    held=0
    try:
        candidates=rss_candidates(fetch(FEED,config["max_feed_bytes"]),config["keywords"])
    except Exception:
        candidates={};held+=1
    if config.get("daily_date_only_youm7_enabled") is True:
        from youm7_original_listing import discover
        try:
            more,failed=(youm7_discover or discover)(config["keywords"],target)
            candidates.update(more);held+=failed
        except Exception:
            held+=1
    entries=state["entries"]
    deadline=monotonic()+120
    candidates={u:t for u,t in candidates.items() if article_id(u) not in entries}
    if len(candidates)>MAX_CANDIDATES:
        held+=len(candidates)-MAX_CANDIDATES
    selected=[];blocked=set()
    # Interleave the two publishers before the bounded overall cap.
    lanes=[[x for x in candidates.items() if publisher_of(x[0])==host]
           for host in ("vetogate.com","youm7.com")]
    from itertools import zip_longest
    ordered=[x for pair in zip_longest(*lanes) for x in pair if x is not None]
    for i,(url,title) in enumerate(ordered[:MAX_CANDIDATES]):
        publisher=publisher_of(url)
        if publisher in blocked:
            held+=1
            continue
        if monotonic()>=deadline:
            held+=1
            break
        path=output/f"date-only-press-{i}.jpg"
        result={}
        try:
            result=capture(url,publisher,path,date_only=True)
            row=validate_capture(url,title,result,path,target,now)
            if not _ministry_term_present(row["headline"],config["keywords"]):
                raise ValueError("date_only_topic_hold")
            prior=[v.get("news",{}) for v in entries.values() if isinstance(v,dict) and v.get("status") in {"reserved","smtp_accepted","hold"}]
            if any(isinstance(x,dict) and x.get("source") in ({"Veto native news RSS","فيتو"} if publisher=="vetogate.com" else {"اليوم السابع"}) and x.get("headline")==row["headline"] and (x.get("published_date_cairo") or str(x.get("published_at_cairo",""))[:10])==row["published_date_cairo"] for x in [*prior,*selected]):
                continue
            selected.append(row)
        except Exception:
            held+=1
            # Never continue hitting a refused/rate-limited publisher.
            if result.get("reason") in {
                "publisher_access_refused","publisher_rate_limited"}:
                blocked.add(publisher)
    return selected, "PARTIAL" if held else ("VERIFIED" if selected else "NO_MATCH_OBSERVED")

def append_section(base,output,rows,status,target):
    from docx import Document
    from docx.shared import Cm
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from PIL import Image
    base_proofs=_proofs(base)
    def links(d):
        return {r.target_ref for r in d.part.rels.values()
                if r.reltype.endswith("/hyperlink") and r.is_external}
    doc=Document(base); original_links=links(doc)
    if len({r["id"] for r in rows})!=len(rows) or any(r["url"] in original_links for r in rows):
        raise ValueError("date_only_duplicate_in_word")
    doc.add_page_break()
    p=doc.add_paragraph();_rtl(p);_run(p,"أخبار موثقة بيوم النشر — ساعة النشر غير مؤكدة",size=18,bold=True)
    p=doc.add_paragraph();_rtl(p);_run(p,"قسم إضافي مستقل عن حصيلة التنبيهات السابقة؛ يشمل يوم التقرير واليوم السابق عند توفر الدليل. لا يثبت مطابقة نافذة الساعة 22:00 أو شمول جميع الأخبار. لا تُحتسب ساعة نشر افتراضية.",size=10)
    p=doc.add_paragraph();_rtl(p);_run(p,"عدد الأخبار الجديدة الموثقة في هذا القسم (فيتو واليوم السابع): "+str(len(rows))+" | حالة الفحص: "+({"VERIFIED":"تم التحقق من المواد المعروضة","NO_MATCH_OBSERVED":"لم تُرصد مواد مطابقة في الصفحات والموجزات المتاحة","PARTIAL":"تغطية جزئية"}.get(status,"التحقق معلق")),bold=True)
    for i,row in enumerate(rows):
        if i:doc.add_page_break()
        p=doc.add_paragraph();_rtl(p);_run(p,row["headline"],size=13,bold=True)
        p=doc.add_paragraph();_rtl(p);_run(p,"المصدر: "+row["source"]+" | يوم النشر: "+row["published_date_cairo"]+" | الساعة غير مؤكدة")
        p=doc.add_paragraph();_rtl(p);_word_hyperlink(p,row["url"])
        with Image.open(row["image_path"]) as im:w,h=im.size
        p=doc.add_paragraph();p.alignment=WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(row["image_path"],width=Cm(min(15,14*w/h)))
    dest=output/"RASD-Daily-With-Date-Only-Press.docx"
    doc.save(dest)
    expected=base_proofs+[{"status":"verified","sha256":r["sha256"]} for r in rows]
    if (_proofs(dest)!=expected or links(Document(dest))!=original_links|{r["url"] for r in rows}
            or not 3000<=dest.stat().st_size<=MAX_WORD_BYTES):
        raise RuntimeError("date_only_word_integrity_hold")
    return dest

def valid_row(r):
    if (original_url(r["url"])!=r["url"] or r["id"]!=article_id(r["url"])
            or r["source"]!=source_of(r["url"]) or not r["headline"]
            or r["publication_time_status"]!="UNVERIFIED_HOUR"
            or date.fromisoformat(r["published_date_cairo"])<ACTIVATION):
        raise ValueError("date_only_row_invalid")


def reserve_daily(ledger,rollup_key,recipient,rows):
    """One atomic CAS for daily message AND every newly included article ID."""
    if not 1<=len(rows)<=MAX_CANDIDATES:
        raise ValueError("date_only_row_count_invalid")
    for r in rows:valid_row(r)
    state,sha=ledger.read()
    digest=hashlib.sha256(recipient.strip().casefold().encode()).hexdigest()
    if not hmac.compare_digest(digest,state["approved_recipient_sha256"]):
        raise ValueError("recipient_not_approved_by_private_ledger")
    if rollup_key in state["entries"]:
        return "not_reserved"
    for key in [rollup_key]+[r["id"] for r in rows]:
        state,action=reserve_entry(state,key,now_iso())
        if action!="reserved":
            raise RuntimeError("date_only_reservation_conflict")
    for r in rows:
        state["entries"][r["id"]].update(kind="daily_date_only_item",
            day_cairo=r["published_date_cairo"],
            news={k:r[k] for k in ("id","url","headline","source","published_date_cairo","publication_time_status")})
    ledger.write(state,sha)
    return "reserved"

def accept_daily(ledger,rollup_key,rows,receipt):
    state,sha=ledger.read()
    for r in rows:
        valid_row(r)
        e=state["entries"].get(r["id"],{})
        if e.get("kind")!="daily_date_only_item" or e.get("news")!={k:r[k] for k in ("id","url","headline","source","published_date_cairo","publication_time_status")}:
            raise RuntimeError("date_only_reserved_identity_hold")
    clock=now_iso()
    for key in [rollup_key]+[r["id"] for r in rows]:
        state=complete_entry(state,key,clock,receipt)
    ledger.write(state,sha)  # no retry on uncertain receipt
