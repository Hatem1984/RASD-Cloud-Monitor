"""Partial-source outage must not stop verified discovery from other feeds."""
import io
import requests
import pytest
from rasd import main

RSS = ('<rss version="2.0"><channel><item><title>وزير التخطيط</title>'
       '<link>https://hapijournal.com/2026/10/13/real-news/</link>'
       '</item></channel></rss>').encode('utf-8')

class Response:
    status_code = 200
    def __init__(self, data):
        self.raw = io.BytesIO(data)
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return None
    def raise_for_status(self):
        pass

def test_partial_feed_failure_maintains_live_coverage(monkeypatch):
    def get(url, *args, **kwargs):
        if 'youm7' in url:
            raise requests.HTTPError('simulated upstream bad XML')
        return Response(RSS)
    monkeypatch.setattr(main.requests, 'get', get)
    cfg = {'feeds': [{'name': 'bad rss', 'url': 'https://www.youm7.com/rss/SectionRss?SectionID=297'},
                     {'name': 'Hapi', 'url': 'https://hapijournal.com/feed/'}]}
    articles, errors = main.fetch_feeds(cfg)
    assert len(errors) == 1 and len(articles) == 1
    assert articles[0]['url'].startswith('https://hapijournal.com/')

def test_all_feeds_failing_does_not_claim_success(tmp_path, monkeypatch):
    cfg = {'feeds': [{'name': 'broken', 'url': 'https://hapijournal.com/feed/'}],
           'keywords': ['وزير التخطيط']}
    monkeypatch.setattr(main, 'fetch_feeds',
                        lambda *a, **k: ([], [{'feed': 'broken', 'reason': 'ParseError'}]))
    with pytest.raises(RuntimeError, match='All configured feeds failed'):
        main.scan(cfg, {'version': 1, 'seen': {}}, tmp_path,
                  dry_run=True, skip_screenshot=True)
