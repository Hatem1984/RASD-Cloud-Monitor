"""Offline request-boundary tests. No GitHub Actions, SMTP, or publisher access."""
import pytest
from rasd.core import publisher_url, feed_url
from rasd.security import approved_publisher_asset
from rasd.screenshots import _safe_request


@pytest.mark.parametrize('u', [
    'http://hapijournal.com/article',
    'https://hapijournal.com:8080/article',
    'https://user:password@hapijournal.com/article',
    'https://hapijournal.com.evil.example/article',
])
def test_publisher_port_scheme_and_credentials_rejected(u):
    assert not publisher_url(u)


@pytest.mark.parametrize('u', [
    'http://hapijournal.com/feed/',
    'https://hapijournal.com:8443/feed/',
])
def test_feed_requires_normal_tls(u):
    assert not feed_url(u)


@pytest.mark.parametrize('article,resource,allow', [
    ('https://hapijournal.com/article','https://hapijournal.com/static/site.css',True),
    ('https://www.elwatannews.com/news/1','https://media.elwatannews.com/images/1.png',True),
    ('https://hapijournal.com/article','https://cdn.evil.example/track.js',False),
    ('https://hapijournal.com/article','https://hapijournal.com.evil.example/x',False),
    ('https://hapijournal.com/article','http://hapijournal.com/x',False),
    ('https://hapijournal.com/article','https://hapijournal.com:9443/x',False),
    ('https://hapijournal.com/article','https://127.0.0.1/private',False),
    ('https://news.google.com/rss/articles/abc','https://hapijournal.com/a',False),
])
def test_browser_origin_restricted(article,resource,allow):
    assert approved_publisher_asset(article,resource) is allow


class _Route:
    def __init__(self, url):
        self.request = type('Request', (), {'url': url})()
        self.action = None

    def continue_(self):
        self.action = 'continue'

    def abort(self):
        self.action = 'abort'


def test_route_callback_rejects_unrelated_requests():
    r = _Route('https://evil.example/pixel.png')
    _safe_request(r, 'https://hapijournal.com/story')
    assert r.action == 'abort'


def test_route_callback_allows_publisher_resources():
    r = _Route('https://hapijournal.com/wp-content/uploads/news.jpg')
    _safe_request(r, 'https://hapijournal.com/story')
    assert r.action == 'continue'
