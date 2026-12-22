"""RASD feasibility prototype: RSS ingestion and persistent URL de-duplication."""
from __future__ import annotations
import hashlib
import ipaddress
import json
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

UTC = timezone.utc

def now_utc():
    return datetime.now(UTC)

def safe_url(url: str) -> bool:
    try:
        p = urlsplit(url)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
            return False
        host = p.hostname.lower()
        if host in ('localhost', 'metadata.google.internal') or host.endswith(('.local', '.internal')):
            return False
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_global
        except ValueError:
            return True
    except Exception:
        return False

def secure_public_url(url: str) -> bool:
    """Only standard HTTPS on TCP 443 can be trusted by the pilot."""
    if not safe_url(url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == 'https' and (parts.port is None or parts.port == 443)
    except ValueError:
        return False

# Explicit pilot allowlist. Extend only after verifying a publisher and its content policy.
TRUSTED_PUBLISHER_HOSTS = frozenset({
    'mped.gov.eg', 'www.mped.gov.eg', 'hapijournal.com', 'www.hapijournal.com',
    'www.elwatannews.com', 'elwatannews.com', 'www.bankygate.com', 'bankygate.com',
})
TRUSTED_FEED_HOSTS = TRUSTED_PUBLISHER_HOSTS | {'news.google.com'}

def publisher_url(url: str) -> bool:
    """Only exact, source-verified pilot publishers can be treated as original URLs."""
    return secure_public_url(url) and urlsplit(url).hostname.lower() in TRUSTED_PUBLISHER_HOSTS

def feed_url(url: str) -> bool:
    return secure_public_url(url) and urlsplit(url).hostname.lower() in TRUSTED_FEED_HOSTS

def verified_article(article) -> bool:
    return article.get('link_type') != 'aggregator' and publisher_url(article.get('url', ''))

def canonical(url: str) -> str:
    p = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False)
         if not (k.lower().startswith('utm_') or k.lower() in {'fbclid', 'gclid'})]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip('/') or '/', urlencode(q), ''))

def key_for(url):
    return hashlib.sha256(canonical(url).encode('utf-8')).hexdigest()[:20]

def xml_text(el, path):
    x = el.find(path)
    return ((x.text or '') if x is not None else '').strip()

def parse_feed(xml_data: bytes, feed_name: str):
    """Parse RSS 2.0 and Atom without executing embedded content."""
    root = ET.fromstring(xml_data)
    out = []
    if root.tag.rsplit('}', 1)[-1] == 'rss':
        items = root.findall('./channel/item')
        for el in items:
            link = xml_text(el, 'link')
            title = xml_text(el, 'title')
            if safe_url(link) and title:
                out.append({'url': link, 'title': title,
                            'source': xml_text(el, 'source') or feed_name, 'feed': feed_name,
                            'link_type': 'aggregator' if urlsplit(link).hostname == 'news.google.com' else 'publisher',
                            'published': xml_text(el, 'pubDate'), 'description': xml_text(el, 'description')[:500]})
    else:
        ns = {'a': 'http://www.w3.org/2005/Atom'}
        items = root.findall('a:entry', ns)
        for el in items:
            links = el.findall('a:link', ns)
            link = next((x.attrib.get('href', '') for x in links if x.attrib.get('rel', 'alternate') == 'alternate'), '')
            if not link and links:
                link = links[0].attrib.get('href', '')
            title = xml_text(el, '{http://www.w3.org/2005/Atom}title')
            if safe_url(link) and title:
                out.append({'url': link, 'title': title, 'source': feed_name, 'feed': feed_name,
                            'link_type': 'aggregator' if urlsplit(link).hostname == 'news.google.com' else 'publisher',
                            'published': xml_text(el, '{http://www.w3.org/2005/Atom}published') or xml_text(el, '{http://www.w3.org/2005/Atom}updated'),
                            'description': xml_text(el, '{http://www.w3.org/2005/Atom}summary')[:500]})
    return out

def relevant(article, keywords):
    sample = (article.get('title', '') + ' ' + article.get('description', '')).lower()
    return any(w.strip().lower() in sample for w in keywords if w.strip())

def parsed_published(date_value):
    if not date_value:
        return None
    try:
        x = parsedate_to_datetime(date_value)
    except Exception:
        try:
            x = datetime.fromisoformat(date_value.replace('Z', '+00:00'))
        except Exception:
            return None
    return x.replace(tzinfo=UTC) if x.tzinfo is None else x.astimezone(UTC)

def load_state(path: Path):
    if not path.exists():
        return {'version': 1, 'seen': {}}
    state = json.loads(path.read_text(encoding='utf-8'))
    if state.get('version') != 1 or not isinstance(state.get('seen'), dict):
        raise ValueError('Unsupported state file format')
    return state

def write_state(path: Path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)

def ingest(state, articles, keywords, max_age_hours=72, clock=None):
    clock = clock or now_utc()
    added = []
    for a in articles:
        if not safe_url(a.get('url', '')) or not relevant(a, keywords):
            continue
        stamp = parsed_published(a.get('published'))
        if stamp and (stamp < clock - timedelta(hours=max_age_hours) or stamp > clock + timedelta(hours=4)):
            continue
        k = key_for(a['url'])
        if k in state['seen']:
            continue
        item = {**a, 'id': k, 'first_seen': clock.isoformat(timespec='seconds'),
                'status': 'pending', 'attempts': 0, 'last_error': '', 'shot_status': 'not_attempted'}
        state['seen'][k] = item
        added.append(item)
    return added

def pending(state, limit):
    return sorted((a for a in state['seen'].values() if a['status'] == 'pending'),
                  key=lambda a: a['first_seen'])[:limit]

def prune(state, keep_days=14, clock=None):
    clock = clock or now_utc()
    old = [k for k, a in state['seen'].items()
           if datetime.fromisoformat(a['first_seen']) < clock - timedelta(days=keep_days)]
    for k in old:
        del state['seen'][k]
    return len(old)
