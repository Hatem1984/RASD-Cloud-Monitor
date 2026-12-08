"""Offline regression for report idempotency and state persistence.

No GitHub Actions minutes, SMTP, browser network or paid services are used.
"""
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from rasd import main


def _synthetic_daily_state(day):
    stamp = day + 'T10:00:00+03:00'
    return {'version': 1, 'seen': {
        'test_article': {'id': 'test_article', 'title': 'وزارة التخطيط — خبر اصطناعي للاختبار',
                         'source': 'TEST ONLY', 'url': 'https://hapijournal.com/test-rasd-does-not-exist',
                         'first_seen': stamp, 'status': 'sent'}}}


def test_only_one_daily_report_mail_on_success(tmp_path, monkeypatch):
    day = datetime.now(ZoneInfo('Africa/Cairo')).date().isoformat()
    state = _synthetic_daily_state(day)
    calls = []
    monkeypatch.setattr(main, 'available', lambda: True)
    monkeypatch.setattr(main, 'make_report', lambda *args, **kwargs:
                        (tmp_path / 'test.docx', tmp_path / 'test.pdf'))
    monkeypatch.setattr(main, 'deliver', lambda *args, **kwargs: calls.append(args))
    first = main.run_report({'report_image_limit': 0}, state, tmp_path,
                            report_date=day, skip_screenshot=True)
    second = main.run_report({'report_image_limit': 0}, state, tmp_path,
                             report_date=day, skip_screenshot=True)
    assert first['email_sent'] is True
    assert second['email_sent'] is False
    assert second['email_error'] == 'already_sent'
    assert len(calls) == 1
    assert day in state['reports_sent']


def test_failed_report_not_marked_sent(tmp_path, monkeypatch):
    day = datetime.now(ZoneInfo('Africa/Cairo')).date().isoformat()
    state = _synthetic_daily_state(day)
    monkeypatch.setattr(main, 'available', lambda: True)
    monkeypatch.setattr(main, 'make_report', lambda *args, **kwargs:
                        (tmp_path / 'test.docx', tmp_path / 'test.pdf'))
    def fail(*args, **kwargs):
        raise OSError('simulated SMTP failure')
    monkeypatch.setattr(main, 'deliver', fail)
    out = main.run_report({'report_image_limit': 0}, state, tmp_path,
                          report_date=day, skip_screenshot=True)
    assert not out['email_sent']
    assert out['email_error'] == 'OSError'
    assert day not in state.get('reports_sent', {})


def test_ignored_state_requires_force_add(tmp_path):
    if subprocess.run(['git', '--version'], capture_output=True).returncode:
        return
    def git(*args):
        return subprocess.run(['git', '-C', str(tmp_path), *args],
                              capture_output=True, text=True)
    assert git('init', '-q').returncode == 0
    (tmp_path / '.gitignore').write_text('seen.json\n', encoding='utf-8')
    (tmp_path / 'seen.json').write_text('{"seen":{}}', encoding='utf-8')
    assert git('add', 'seen.json').returncode != 0
    assert git('add', '-f', 'seen.json').returncode == 0
    assert 'seen.json' in git('diff', '--cached', '--name-only').stdout
