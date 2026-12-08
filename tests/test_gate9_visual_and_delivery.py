"""Gate 9 safety regressions; synthetic feeds, no SMTP or network."""
from PIL import Image, ImageDraw
from rasd import main
from rasd.visual_check import assess_image


def test_blank_screenshot_rejected(tmp_path):
    path = tmp_path / 'blank.jpg'
    Image.new('RGB', (1200, 900), (244, 245, 249)).save(path)
    result = assess_image(path)
    assert not result['accepted'] and result['reason'] == 'near_blank'


def test_content_screenshot_accepted(tmp_path):
    path = tmp_path / 'valid.jpg'
    image = Image.new('RGB', (1200, 900), 'white')
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1200, 140), fill=(20, 20, 45))
    for y in range(220, 750, 50):
        draw.rectangle((130, y, 1020, y + 17), fill=(50, 50, 50))
    image.save(path)
    result = assess_image(path)
    assert result['accepted'] and result['reason'] == 'ok'


def test_small_or_invalid_screenshot_rejected(tmp_path):
    path = tmp_path / 'small.jpg'
    Image.new('RGB', (8, 8), 'black').save(path)
    assert assess_image(path)['reason'] == 'image_dimensions_too_small'
    path.write_text('not a jpeg')
    assert assess_image(path)['reason'] == 'invalid_image'


def example_article():
    return {'url': 'https://www.elwatannews.com/news/details/8375816',
            'title': 'وزير التخطيط يشارك في اجتماع دولي', 'source': 'الوطن',
            'description': '', 'published': '', 'link_type': 'publisher'}


def test_failed_screenshot_keeps_alert_pending_and_never_emails(tmp_path, monkeypatch):
    config = {'feeds': [{'name': 'News', 'url': 'https://hapijournal.com/feed/'}],
              'keywords': ['وزير التخطيط'], 'max_alerts_per_run': 4}
    state = {'version': 1, 'seen': {}}
    monkeypatch.setattr(main, 'fetch_feeds', lambda *a, **kw: ([example_article()], []))
    monkeypatch.setattr(main, 'available', lambda: True)
    monkeypatch.setattr(main, 'capture', lambda *a, **kw: (False, 'near_blank'))
    sent = []
    monkeypatch.setattr(main, 'deliver', lambda *a, **kw: sent.append(a))
    result = main.scan(config, state, tmp_path, dry_run=False)
    assert result['alerts_sent'] == 0
    assert result['alerts_held_no_valid_screenshot'] == 1
    assert len(sent) == 0 and len(state['seen']) == 1
    item = next(iter(state['seen'].values()))
    assert item['status'] == 'pending' and item['attempts'] == 1


def test_valid_screenshot_sends_only_once(tmp_path, monkeypatch):
    config = {'feeds': [{'name': 'News', 'url': 'https://hapijournal.com/feed/'}],
              'keywords': ['وزير التخطيط'], 'max_alerts_per_run': 4}
    state = {'version': 1, 'seen': {}}
    monkeypatch.setattr(main, 'fetch_feeds', lambda *a, **kw: ([example_article()], []))
    monkeypatch.setattr(main, 'available', lambda: True)
    monkeypatch.setattr(main, 'capture', lambda *a, **kw: (True, 'ok'))
    sent = []
    monkeypatch.setattr(main, 'deliver', lambda *a, **kw: sent.append(a))
    first = main.scan(config, state, tmp_path, dry_run=False)
    second = main.scan(config, state, tmp_path, dry_run=False)
    assert first['alerts_sent'] == 1 and second['alerts_sent'] == 0
    assert len(sent) == 1
    assert next(iter(state['seen'].values()))['status'] == 'sent'
