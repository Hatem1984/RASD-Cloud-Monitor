"""Bounded public press discovery audit. Hints never become report articles.

No emails, ledger access, publisher redirects, new permissions or evidence.
Only aggregate registered-publisher counts are printed to hosted diagnostics.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from xml.etree import ElementTree as ET

from monitor import RejectRedirect, _ministry_term_present, safe_source_failure_code

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 1_000_000
TERMS_INDICES = (0, 1, 19)
PROVIDER = "https://news.google.com/rss/search?"
EXCLUDED = {"official_primary", "official_primary_or_research",
            "international_official_reference"}
EGYPT_CATEGORIES = {"national_press", "general_press", "news_agency",
                    "business_press", "english_egypt_press",
                    "egypt_independent_press", "egypt_broadcaster"}

def profile():
    cfg = json.loads((ROOT/"sources_newsroom_active.json").read_text("utf-8"))
    catalog = []
    for filename in ("research_sources_top50.json","research_sources_extension_50.json"):
        catalog.extend(json.loads((ROOT/filename).read_text("utf-8"))["sources"])
    hosts = {x["publisher_host"]: (x["id"],x["category"] in EGYPT_CATEGORIES)
             for x in catalog if x["category"] not in EXCLUDED}
    for host, base in (("m.youm7.com","youm7.com"),("m.akhbarelyom.com","akhbarelyom.com")):
        if base in hosts:
            hosts[host] = hosts[base]
    return cfg, hosts

def endpoint(term, keywords):
    if term not in keywords or not term or '"' in term:
        raise ValueError("unapproved_press_term")
    return PROVIDER + urlencode({"q":f'"{term}" when:3d -site:mped.gov.eg',
                                  "hl":"ar","gl":"EG","ceid":"EG:ar"})

def host_identity(value):
    try:
        u = urlsplit(value)
        if (u.scheme != "https" or not u.hostname or u.username or u.password
                or u.port not in (None,443)):
            return ""
        return u.hostname.removeprefix("www.")
    except ValueError:
        return ""

def parse_hints(raw, now, terms, hosts):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("naive_press_clock")
    if len(raw)>MAX_BYTES or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("unsafe_press_xml")
    root=ET.fromstring(raw)
    if root.tag!="rss" or root.find("channel") is None:
        raise ValueError("invalid_press_rss")
    nodes=root.findall("./channel/item")
    hints={}
    for n in nodes:
        source=n.find("source")
        if source is None:
            continue
        identity=hosts.get(host_identity(source.get("url","")))
        if identity is None:
            continue
        publisher, egyptian=identity
        title=" ".join((n.findtext("title") or "").split())[:400]
        if not title or not _ministry_term_present(title,terms):
            continue
        # Broad regional press must mention Egypt in the headline itself.
        if not egyptian and not _ministry_term_present(title,["مصر","المصري","المصرية","Egypt","Egyptian"]):
            continue
        try:
            stamp=parsedate_to_datetime(n.findtext("pubDate") or "")
            if stamp.tzinfo is None or not now-timedelta(hours=72)<=stamp<=now:
                continue
        except (ValueError,TypeError,OverflowError):
            continue
        # Index time and title are leads ONLY; no link is resolved or admitted.
        hints[(publisher,title.casefold())]={"publisher_id":publisher,"headline_hint":title}
    return len(nodes), hints

def fetch(url):
    if not url.startswith(PROVIDER):
        raise ValueError("press_provider_not_approved")
    with build_opener(RejectRedirect()).open(Request(url),timeout=10) as r:
        if r.status!=200 or r.geturl()!=url:
            raise ValueError("press_provider_redirect")
        return r.read(MAX_BYTES+1)

def audit(now, *, loader=profile, reader=fetch):
    cfg,hosts=loader()
    terms=[cfg["keywords"][i] for i in TERMS_INDICES]
    active={x["id"] for x in cfg["feeds"]}
    daily_only=set()
    if cfg.get("daily_date_only_press_enabled") is True:
        daily_only.add("vetogate")
        if cfg.get("daily_date_only_youm7_enabled") is True:
            daily_only.add("youm7")
    results=[]
    unique={}
    for term in terms:
        try:
            count,hints=parse_hints(reader(endpoint(term,cfg["keywords"])),now,terms,hosts)
            unique.update(hints)
            results.append({"status":"ok","provider_entries":count,"provider_cap_reached":count>=100})
        except Exception as exc:
            code=safe_source_failure_code(exc)
            results.append({"status":"HOLD","reason":code})
            if code in {"http_401","http_403","http_429","feed_redirect_blocked"}:
                break
    counts={}
    for hint in unique.values():
        key=hint["publisher_id"]
        counts[key]=counts.get(key,0)+1
    return {"status":"DISCOVERY_HINTS_ONLY_NOT_ARTICLE_EVIDENCE",
            "coverage":"PARTIAL_OR_UNKNOWN",
            "query_count":len(results),"queries":results,
            "registered_press_hints":len(unique),
            "registered_publishers_observed":len(counts),
            "unmonitored_publisher_ids":sorted(set(counts)-active-daily_only),
            "not_in_interval_rss_publisher_ids":sorted(set(counts)-active),
            "date_only_daily_publisher_ids_observed":sorted(set(counts)&daily_only),
            "counts_by_registered_publisher":dict(sorted(counts.items())),
            "source_activation":False,"email_sent":False,
            "report_created":False,"index_dates_are_not_publication_proof":True}

if __name__=="__main__":
    print(json.dumps(audit(datetime.now(timezone.utc)),ensure_ascii=False,sort_keys=True))
