"""Generate Arabic Word and PDF with real screenshots only."""
from __future__ import annotations
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import subprocess
import shutil
from docx import Document
from docx.shared import Inches, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

CAIRO = ZoneInfo('Africa/Cairo')

def rtl(p):
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    pPr = p._p.get_or_add_pPr()
    bidi = OxmlElement('w:bidi')
    bidi.set(qn('w:val'), '1')
    pPr.append(bidi)

def add_line(doc, text, size=10, bold=False):
    p = doc.add_paragraph()
    rtl(p)
    run = p.add_run(text)
    run.bold = bold
    run.font.name = 'DejaVu Sans'
    run.font.size = Pt(size)
    return p

def make_report(items, date_label, folder, screenshots=None, pdf=True):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    shots = screenshots or {}
    doc = Document()
    sec = doc.sections[0]
    sec.right_margin = Inches(0.73)
    sec.left_margin = Inches(0.73)
    add_line(doc, 'RASD | تقرير الرصد الإعلامي التجريبي', 16, True)
    add_line(doc, 'تاريخ الرصد: ' + date_label, 11, True)
    add_line(doc, 'غير معتمد رسميًا | يعتمد على المصادر الممكن الوصول إليها', 9)
    add_line(doc, f'إجمالي الأخبار المسجلة: {len(items)} | صور مرفقة: {sum(bool(shots.get(x["id"])) for x in items)}', 10, True)
    counts = Counter(x['source'] for x in items)
    add_line(doc, 'توزيع المصادر: ' + ('، '.join(f'{k}: {v}' for k, v in counts.items()) or 'لا توجد أخبار'), 9)
    add_line(doc, 'ملخص تحليلي: إحصاءات التغطية فقط. لا يوجد تحليل انطباعات آلي بالذكاء الاصطناعي في هذه النسخة.', 9)
    for idx, a in enumerate(items, 1):
        add_line(doc, f'{idx}. {a["title"]}', 11, True)
        add_line(doc, f'المصدر: {a["source"]} | الاكتشاف: {a["first_seen"]}', 9)
        add_line(doc, 'الرابط: ' + a['url'], 8)
        shot = shots.get(a['id'])
        if shot and Path(shot).is_file():
            p = doc.add_paragraph()
            rtl(p)
            p.add_run().add_picture(str(shot), width=Inches(4.8))
        else:
            add_line(doc, 'الصورة: غير متاحة في هذه النسخة؛ راجع رابط المصدر.', 8)
    docx = folder / f'RASD-{date_label}.docx'
    doc.save(docx)
    pdf_path = None
    if pdf:
        libreoffice = shutil.which('libreoffice') or shutil.which('soffice')
        if not libreoffice:
            raise RuntimeError('LibreOffice required for Arabic PDF')
        result = subprocess.run([libreoffice, '-env:UserInstallation=file:///tmp/rasd_lo_profile',
                                 '--headless', '--convert-to', 'pdf', '--outdir', str(folder), str(docx)],
                                capture_output=True, text=True, timeout=120)
        pdf_path = docx.with_suffix('.pdf')
        if result.returncode or not pdf_path.exists():
            raise RuntimeError(f'PDF conversion failed status={result.returncode}')
    return docx, pdf_path

def items_for_day(state, day):
    items = []
    for article in state['seen'].values():
        when = datetime.fromisoformat(article['first_seen']).astimezone(CAIRO)
        if when.date().isoformat() == day:
            items.append(article)
    return sorted(items, key=lambda a: a['first_seen'])
