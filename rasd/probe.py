"""Read-only feasibility probe for publisher screenshots (never sends email)."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from .screenshots import capture, offline_browser_smoke
from .core import safe_url

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--evidence', default='evidence/live_source_check_2026-10-12.json')
    parser.add_argument('--outdir', default='out/probe')
    parser.add_argument('--max-pages', type=int, default=3)
    parser.add_argument('--mode', choices=['offline', 'publisher'], default='offline')
    args = parser.parse_args()
    output = Path(args.outdir)
    output.mkdir(parents=True, exist_ok=True)
    if args.mode == 'offline':
        stats = offline_browser_smoke(output / 'browser_fixture.png')
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return
    if not (1 <= args.max_pages <= 5):
        raise SystemExit('max-pages must be 1..5')
    pages = json.loads(Path(args.evidence).read_text(encoding='utf-8'))['pages'][:args.max_pages]
    results = []
    for index, article in enumerate(pages, 1):
        url = article['url']
        if not safe_url(url):
            results.append({'publisher': article['publisher'], 'ok': False, 'reason': 'unsafe_url'})
            continue
        target = output / f'publisher_{index:02d}.jpg'
        ok, reason = capture(url, target)
        results.append({'publisher': article['publisher'], 'url': url,
                        'ok': ok, 'reason': reason, 'image': target.name if ok else None})
    metrics = {'type': 'actual_publisher_pages', 'attempted': len(results),
               'captured': sum(item['ok'] for item in results), 'items': results}
    (output / 'results.json').write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    if not metrics['captured']:
        raise SystemExit('No genuine publisher screenshots captured')
if __name__ == '__main__':
    main()
