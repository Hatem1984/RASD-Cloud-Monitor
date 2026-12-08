"""RASD manual pilot CLI. Never send without secrets and an explicit live run."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from .core import load_state, write_state, ingest, pending, prune, verified_article, feed_url
from .transport import deliver, alert_body, available
from .screenshots import capture
from .report import make_report, items_for_day

def fetch_feeds(conf, fixture=''):
    from .core import parse_feed
    articles, errors = [], []
    for feed in conf['feeds']:
        try:
            if fixture:
                data = Path(fixture).read_bytes()
            else:
                if not feed_url(feed['url']):
                    raise ValueError('RSS host is not in the verified pilot allowlist')
                with requests.get(feed['url'], timeout=16, allow_redirects=False, headers={
                    'User-Agent': 'RASD-Pilot/0.1 (media-monitoring test)'
                }, stream=True) as response:
                    if 300 <= response.status_code < 400:
                        raise ValueError('feed_redirect_blocked')
                    response.raise_for_status()
                    data = response.raw.read(1_500_001)
                    if len(data) > 1_500_000:
                        raise ValueError('RSS too large')
            articles.extend(parse_feed(data, feed['name']))
        except Exception as exc:
            errors.append({'feed':feed['name'], 'reason':type(exc).__name__})
    return articles, errors

def scan(conf, state, outdir, fixture='', dry_run=False, skip_screenshot=False):
    if not dry_run and not available():
        raise RuntimeError('Missing Gmail secrets: refusing to claim a successful live scan')
    articles, errors = fetch_feeds(conf, fixture)
    if errors and len(errors) == len(conf['feeds']):
        raise RuntimeError('All configured feeds failed; news coverage cannot be confirmed')
    added = ingest(state, articles, conf['keywords'], max_age_hours=conf.get('max_age_hours',72))
    stats = {'sources_checked':len(conf['feeds']), 'feed_errors':errors, 'feed_entries':len(articles),
             'aggregator_links':sum(a.get('link_type') == 'aggregator' for a in articles),
             'unverified_discoveries':sum(not verified_article(a) for a in state['seen'].values()),
             'new_items':len(added), 'alerts_sent':0, 'pending_after':0,
             'alerts_failed':0,'screenshots_failed':0,'dry_run':dry_run}
    # Aggregator discoveries stay in state but cannot be emailed or presented as publisher captures.
    verified_pending = [a for a in pending(state, len(state['seen'])) if verified_article(a)]
    for article in verified_pending[:conf.get('max_alerts_per_run',5)]:
        image_path = outdir / 'screenshots' / (article['id'] + '.jpg')
        if skip_screenshot:
            image_ok, reason = False, 'disabled_in_test'
        else:
            image_ok, reason = capture(article['url'], image_path)
        article['shot_status'] = ('aggregator_screenshot_only' if article.get('link_type') == 'aggregator' else 'captured') if image_ok else 'unavailable:' + reason
        if not image_ok:
            stats['screenshots_failed'] += 1
        if dry_run:
            folder = outdir / 'preview'
            folder.mkdir(parents=True, exist_ok=True)
            (folder / (article['id'] + '.txt')).write_text(alert_body(article,image_ok),encoding='utf-8')
            continue
        # Only send a news alert if a validated publisher screenshot exists.
        # Keep failures pending so the next scan can retry instead of claiming success.
        if not image_ok:
            article['attempts'] += 1
            article['last_error'] = 'screenshot_' + reason
            stats['alerts_held_no_valid_screenshot'] = stats.get('alerts_held_no_valid_screenshot', 0) + 1
            continue
        try:
            deliver('RASD | ' + article['title'][:150], alert_body(article,image_ok),
                    [image_path])
            article['status'] = 'sent'
            article['last_error'] = ''
            stats['alerts_sent'] += 1
        except Exception as exc:
            article['attempts'] += 1
            article['last_error'] = type(exc).__name__
            stats['alerts_failed'] += 1
    stats['pending_after'] = sum(article['status']=='pending' for article in state['seen'].values())
    prune(state, keep_days=conf.get('retention_days',14))
    return stats

def run_report(conf, state, outdir, dry_run=False, skip_screenshot=False, report_date=''):
    if not dry_run and not available():
        raise RuntimeError('Missing Gmail secrets: refusing to claim report delivery')
    day = report_date or datetime.now(ZoneInfo('Africa/Cairo')).date().isoformat()
    if not dry_run and day in state.get('reports_sent', {}):
        return {'date': day, 'stories': 0, 'screenshots': 0, 'docx': None, 'pdf': None,
                'email_sent': False, 'email_error': 'already_sent', 'dry_run': False}
    items = [a for a in items_for_day(state,day) if verified_article(a)]
    if not items:
        return {'date': day, 'stories': 0, 'screenshots': 0, 'docx': None, 'pdf': None,
                'email_sent': False, 'email_error': 'no_stories_to_report', 'dry_run': dry_run}
    screenshots = {}
    for article in items[:conf.get('report_image_limit',8)]:
        if not skip_screenshot:
            target = outdir / 'report-shots' / (article['id'] + '.jpg')
            ok, _ = capture(article['url'],target)
            if ok:
                screenshots[article['id']] = target
    docx,pdf = make_report(items,day,outdir / 'reports',screenshots,pdf=True)
    sent,error = False,''
    if not dry_run:
        try:
            deliver('RASD | التقرير اليومي | ' + day,
                    'تقرير رصد إعلامي تجريبي. ملفا Word وPDF مرفقان.\n'
                    'التغطية محدودة بالمصادر المتاحة.\n',[docx,pdf])
            sent = True
            # Recorded in the state branch after a successful SMTP acknowledgement.
            state.setdefault('reports_sent', {})[day] = datetime.now(ZoneInfo('Africa/Cairo')).isoformat(timespec='seconds')
        except Exception as exc:
            error = type(exc).__name__
    return {'date':day,'stories':len(items),'screenshots':len(screenshots),
            'docx':str(docx),'pdf':str(pdf),'email_sent':sent,
            'email_error':error,'dry_run':dry_run}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('mode', choices=('scan','report'))
    parser.add_argument('--config',default='config.json')
    parser.add_argument('--state',default='seen.json')
    parser.add_argument('--outdir',default='out')
    parser.add_argument('--fixture',default='')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--skip-screenshot',action='store_true')
    parser.add_argument('--report-date',default='')
    args=parser.parse_args()
    conf=json.loads(Path(args.config).read_text(encoding='utf-8'))
    state=load_state(Path(args.state))
    outdir=Path(args.outdir)
    outdir.mkdir(parents=True,exist_ok=True)
    result=(scan(conf,state,outdir,args.fixture,args.dry_run,args.skip_screenshot)
            if args.mode=='scan' else
            run_report(conf,state,outdir,args.dry_run,args.skip_screenshot,args.report_date))
    # Dry-run must never mutate the persistent state.
    if not args.dry_run:
        write_state(Path(args.state),state)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if args.mode=='report' and not args.dry_run and not result['email_sent'] and result.get('email_error') != 'already_sent':
        raise SystemExit(2)

if __name__=='__main__':
    main()
