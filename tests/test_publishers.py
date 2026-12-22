"""No-network acceptance tests: direct-publisher feed is eligible, aggregators aren't."""
from pathlib import Path
from rasd import core, main
from rasd.screenshots import capture

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item><title>وزارة التخطيط — خبر اختبار حابي الاصطناعي</title>
<link>https://hapijournal.com/2026/10/13/rasd-synthetic-test/</link>
</item>
<item><title>وزير التخطيط — اكتشاف Google News اصطناعي</title>
<link>https://news.google.com/rss/articles/synthetic-only</link>
<source>TEST Publisher</source></item>
</channel></rss>""".encode('utf-8')


def test_exact_publisher_allowlist():
    assert core.publisher_url('https://hapijournal.com/2026/10/12/story')
    assert core.publisher_url('https://mped.gov.eg/singlenews?id=7248')
    assert core.publisher_url('https://www.elwatannews.com/news/details/8375816')
    assert not core.publisher_url('https://news.google.com/rss/articles/abc')
    assert not core.publisher_url('https://hapijournal.com.evil.example/path')
    assert not core.publisher_url('https://attacker.example/')
    assert core.feed_url('https://news.google.com/rss/search?q=x')
    assert core.feed_url('https://hapijournal.com/feed/')
    assert not core.feed_url('https://attacker.example/rss')


def test_only_direct_publisher_is_eligible_for_alert_preview(tmp_path, monkeypatch):
    fixture = tmp_path / 'publisher-and-aggregator.xml'
    fixture.write_bytes(RSS)
    config = {'feeds': [{'name':'Hapi verified fixture', 'url':'https://hapijournal.com/feed/'}],
              'keywords':['وزارة التخطيط', 'وزير التخطيط'],
              'max_alerts_per_run':5}
    state = {'version':1,'seen':{}}
    monkeypatch.setattr(main, 'deliver', lambda *a,**k:
                        (_ for _ in ()).throw(AssertionError('cannot send during dry-run')))
    metrics = main.scan(config, state, tmp_path / 'out', fixture=str(fixture),
                        dry_run=True, skip_screenshot=True)
    assert metrics['new_items'] == 2
    assert metrics['unverified_discoveries'] == 1
    assert metrics['aggregator_links'] == 1
    previews = list((tmp_path / 'out' / 'preview').glob('*.txt'))
    assert len(previews) == 1
    assert 'حابي' in previews[0].read_text(encoding='utf-8')
    assert len([x for x in state['seen'].values() if x['status'] == 'pending']) == 2


def test_unverified_links_cannot_be_screenshotted(tmp_path):
    dest = tmp_path / 'page.jpg'
    ok, reason = capture('https://unknown-publisher.example/minister', dest)
    assert not ok and reason == 'untrusted_publisher'
    assert not dest.exists()
