"""Screenshot safety gates without downloading a browser or contacting a website."""
from rasd.screenshots import capture

def test_aggregator_never_passes_as_publisher_screenshot(tmp_path):
    target = tmp_path / 'fake.jpg'
    ok, reason = capture('https://news.google.com/rss/articles/abc', target)
    assert not ok and reason == 'aggregator_link_unresolved'
    assert not target.exists()

def test_private_network_url_never_screenshotted(tmp_path):
    target = tmp_path / 'unsafe.jpg'
    ok, reason = capture('http://127.0.0.1/metadata', target)
    assert not ok and reason == 'unsafe_url'
    assert not target.exists()
