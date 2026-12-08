"""Explicitly synthetic report preview. No network, browser or Gmail send."""
from __future__ import annotations
import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from .core import parse_feed, ingest
from .report import make_report


def generate_preview(folder: Path, with_pdf: bool = True):
    """Fixture documents are intentionally separate from verified media reports."""
    day = datetime.now(ZoneInfo('Africa/Cairo')).date().isoformat()
    fixture = Path(__file__).resolve().parent.parent / 'tests' / 'fixtures' / 'brief.xml'
    articles = parse_feed(fixture.read_bytes(), 'SYNTHETIC FIXTURE — NOT NEWS')
    state = {'version': 1, 'seen': {}}
    selected = ingest(state, articles, ['وزارة التخطيط', 'وزير التخطيط'])
    if not selected:
        raise RuntimeError('The synthetic preview fixture did not contain expected test items')
    for article in selected:
        article['source'] = 'SYNTHETIC FIXTURE — NOT NEWS'
        article['title'] = '[TEST ONLY] ' + article['title']
        article['link_type'] = 'synthetic'
    return make_report(selected, day, Path(folder), screenshots={}, pdf=with_pdf)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--outdir', default='out/reports')
    args = parser.parse_args()
    docx, pdf = generate_preview(Path(args.outdir), with_pdf=True)
    print('SYNTHETIC REPORT PREVIEW ONLY')
    print('DOCX:', docx)
    print('PDF:', pdf)


if __name__ == '__main__':
    main()
