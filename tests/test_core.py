from datetime import datetime,timezone
from pathlib import Path
from rasd.core import parse_feed,ingest,load_state,write_state,key_for,safe_url,prune,pending,canonical
from rasd.report import make_report

FIXTURE=Path(__file__).parent/'fixtures'/'brief.xml'

def test_rss_relevance_and_duplicate():
    articles=parse_feed(FIXTURE.read_bytes(),'Fixture (synthetic)')
    assert len(articles)==4
    state={'version':1,'seen':{}}
    now=datetime(2026,10,13,1,0,tzinfo=timezone.utc)
    added=ingest(state,articles,['وزارة التخطيط','وزير التخطيط'],clock=now)
    assert len(added)==2
    assert len(pending(state,5))==2
    assert canonical('https://example.com/news/alpha?utm_source=x')==canonical('https://example.com/news/alpha')
    assert key_for('https://example.com/news/alpha') in state['seen']

def test_persistent_dedup(tmp_path):
    state={'version':1,'seen':{}}
    ingest(state,parse_feed(FIXTURE.read_bytes(),'Synthetic'),['وزارة التخطيط','وزير التخطيط'])
    state_path=tmp_path/'state.json'
    write_state(state_path,state)
    loaded=load_state(state_path)
    assert len(loaded['seen'])==2
    assert not ingest(loaded,parse_feed(FIXTURE.read_bytes(),'Synthetic'),['وزارة التخطيط','وزير التخطيط'])

def test_unsafe_urls():
    assert not safe_url('http://127.0.0.1/x')
    assert not safe_url('http://169.254.169.254/metadata')
    assert not safe_url('file:///etc/passwd')
    assert not safe_url('http://localhost/admin')
    assert safe_url('https://example.com/news')

def test_word_report(tmp_path):
    articles=parse_feed(FIXTURE.read_bytes(),'Synthetic')
    state={'version':1,'seen':{}}
    items=ingest(state,articles,['وزارة التخطيط','وزير التخطيط'])
    path,pdf=make_report(items,'2026-10-13',tmp_path,screenshots={},pdf=False)
    assert path.is_file() and path.stat().st_size>25000
    assert pdf is None
    from docx import Document
    text='\n'.join(p.text for p in Document(path).paragraphs)
    assert 'تقرير الرصد' in text
    assert 'غير معتمد' in text
    assert 'https://example.com/news/alpha' in text

def test_state_prune(tmp_path):
    state={'version':1,'seen':{}}
    ingest(state,parse_feed(FIXTURE.read_bytes(),'Synthetic'),['وزارة التخطيط','وزير التخطيط'],clock=datetime(2026,10,1,tzinfo=timezone.utc))
    assert prune(state,keep_days=5,clock=datetime(2026,10,13,tzinfo=timezone.utc))==2
    assert not state['seen']
