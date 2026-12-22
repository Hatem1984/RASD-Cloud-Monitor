"""Two reviewed first-party Youm7 section pages. Discovery only."""
from datetime import date,timedelta
from html.parser import HTMLParser
import re
from urllib.parse import quote,unquote,urlsplit,urljoin
from urllib.request import Request,build_opener
from monitor import RejectRedirect,_ministry_term_present,safe_source_failure_code

HOST="www.youm7.com"
BASE="https://"+HOST
PAGES=tuple(BASE+"/Section/"+quote(title)+"/"+number+"/1" for title,number in (
    ("تقارير-مصرية","97"),("اقتصاد-وبورصة","297")))
ARTICLE=re.compile(r"/story/(20[0-9]{2})/([0-9]{1,2})/([0-9]{1,2})/([^/]+)/([0-9]{5,12})")
MAX_BYTES=3_000_000

def original_url(url):
    p=urlsplit(url)
    path=unquote(p.path,errors="strict")
    if (p.scheme!="https" or p.netloc!=HOST or p.query or p.fragment
            or any(c.isspace() or ord(c)<32 or c in "%\\?#" for c in path)):
        raise ValueError("youm7_original_identity_hold")
    match=ARTICLE.fullmatch(path)
    if not match:
        raise ValueError("youm7_original_identity_hold")
    date(*map(int,match.groups()[:3]))
    return BASE+quote(path,safe="/.-")

class Listing(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.href=None
        self.parts=[]
        self.links=[]
    def handle_starttag(self,tag,attrs):
        if tag=="a":
            self.href=dict(attrs).get("href")
            self.parts=[]
    def handle_data(self,data):
        if self.href is not None:self.parts.append(data)
    def handle_endtag(self,tag):
        if tag=="a" and self.href is not None:
            self.links.append((self.href," ".join(" ".join(self.parts).split())))
            self.href=None

def parse_listing(raw,page,keywords,target):
    if page not in PAGES or len(raw)>MAX_BYTES:
        raise ValueError("youm7_listing_scope_hold")
    parser=Listing()
    parser.feed(raw.decode("utf-8",errors="strict"))
    found={};all_links=set()
    for href,title in parser.links:
        try:
            url=original_url(urljoin(page,href))
        except (ValueError,UnicodeError):
            continue
        if not title:continue
        all_links.add(url)
        # URL date limits discovery only; original page metadata verifies day.
        match=ARTICLE.fullmatch(unquote(urlsplit(url).path))
        hint_day=date(*map(int,match.groups()[:3]))
        if hint_day not in {target,target-timedelta(days=1)}:
            continue
        if not _ministry_term_present(title,keywords):continue
        if url in found and found[url]!=title:
            raise ValueError("youm7_listing_title_conflict")
        found[url]=title
    if not all_links:raise ValueError("youm7_listing_no_article_links")
    return found

def read_listing(url):
    if url not in PAGES:raise ValueError("youm7_listing_endpoint_hold")
    with build_opener(RejectRedirect()).open(Request(url,headers={
        "User-Agent":"RASD-Cloud-Public-Monitor/0.1"}),timeout=10) as response:
        if response.status!=200 or response.geturl()!=url:
            raise ValueError("youm7_listing_redirect_hold")
        return response.read(MAX_BYTES+1)

def discover(keywords,target,*,reader=read_listing):
    found={};held=0;refused=False
    for page in PAGES:
        try:
            rows=parse_listing(reader(page),page,keywords,target)
            for url,title in rows.items():
                if url in found and found[url]!=title:
                    raise ValueError("youm7_listing_title_conflict")
            found.update(rows)
        except Exception as e:
            held+=1
            if safe_source_failure_code(e) in {"http_401","http_403","http_429","feed_redirect_blocked"}:
                refused=True
                break
    # Do not visit article pages after publisher refusal/rate limit.
    return ({} if refused else found),held
