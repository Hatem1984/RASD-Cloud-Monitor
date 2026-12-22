"""Risk-focused offline regression tests; no network or email is used."""
from pathlib import Path
from rasd import core, main, transport

def test_google_news_publisher_and_aggregator_disclosure():
    xml = (b'<rss version="2.0"><channel><item>'
           b'<title>Ministry planning</title>'
           b'<link>https://news.google.com/rss/articles/abc</link>'
           b'<source url="https://example.org">Publisher Name</source>'
           b'</item></channel></rss>')
    stories = core.parse_feed(xml, 'RSS Discovery')
    assert len(stories) == 1
    a = stories[0]
    assert a['source'] == 'Publisher Name'
    assert a['feed'] == 'RSS Discovery'
    assert a['link_type'] == 'aggregator'
    a['first_seen'] = '2026-10-13T01:00:00+00:00'
    text = transport.alert_body(a, False)
    assert 'Google News' in text
    assert 'Publisher Name' in text

def test_pilot_recipient_is_restricted(monkeypatch):
    monkeypatch.setenv('GMAIL_USER', 'sender@gmail.com')
    monkeypatch.setenv('GMAIL_APP_PASSWORD', 'dummy-not-real')
    monkeypatch.setenv('TO_EMAIL', 'other@example.com')
    assert not transport.available()
    try:
        transport.deliver('x', 'y')
        assert False, 'Unauthorized address must be rejected'
    except RuntimeError as exc:
        assert 'unauthorized recipient' in str(exc)
    monkeypatch.setenv('TO_EMAIL', transport.PILOT_RECIPIENT)
    assert transport.available()

def test_no_empty_daily_report_or_email(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'available', lambda: True)
    monkeypatch.setattr(main, 'deliver', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('email attempted')))
    outcome = main.run_report({'report_image_limit': 2}, {'version': 1, 'seen': {}},
                              tmp_path, dry_run=False, skip_screenshot=True,
                              report_date='2026-10-13')
    assert outcome['email_sent'] is False
    assert outcome['email_error'] == 'no_stories_to_report'
    assert not list(tmp_path.rglob('*.docx'))
    assert not list(tmp_path.rglob('*.pdf'))

def test_dry_run_fixture_never_sends(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'available', lambda: False)
    monkeypatch.setattr(main, 'deliver', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('email attempted')))
    config = {'feeds': [{'name': 'Fixture', 'url': 'https://example.com/rss'}],
              'keywords': ['وزارة التخطيط', 'وزير التخطيط'], 'max_alerts_per_run': 5}
    fixture = Path(__file__).parent / 'fixtures' / 'brief.xml'
    state = {'version': 1, 'seen': {}}
    stats = main.scan(config, state, tmp_path, fixture=str(fixture), dry_run=True,
                      skip_screenshot=True)
    assert stats['alerts_sent'] == 0
    assert stats['new_items'] == 2
    assert stats['pending_after'] == 2
    assert stats['unverified_discoveries'] == 2
    # Synthetic example.com URLs are unapproved; discovery is retained without sending.
    assert len(list((tmp_path / 'preview').glob('*.txt'))) == 0
