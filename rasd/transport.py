"""Send opt-in Gmail alerts using SMTP credentials stored as GitHub Secrets."""
from __future__ import annotations
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

# RASD Pilot: fixed permitted recipient; friend deployments require a separate reviewed configuration.
PILOT_RECIPIENT = 'hatem.nageeb@gmail.com'

def available():
    return bool(os.environ.get('GMAIL_USER') and os.environ.get('GMAIL_APP_PASSWORD') and os.environ.get('TO_EMAIL') == PILOT_RECIPIENT)

def deliver(subject, body, attachments=()):
    if not available():
        raise RuntimeError('Gmail credentials missing or unauthorized recipient; nothing sent')
    message = EmailMessage()
    message['From'] = os.environ['GMAIL_USER']
    message['To'] = os.environ['TO_EMAIL']
    message['Subject'] = subject
    message.set_content(body)
    for item in attachments:
        path = Path(item)
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f'Nonexistent/empty attachment: {path.name}')
        suffix = path.suffix.lower().lstrip('.')
        mime = {'jpg': ('image','jpeg'), 'jpeg': ('image','jpeg'), 'png': ('image','png'),
                'docx': ('application','vnd.openxmlformats-officedocument.wordprocessingml.document'),
                'pdf': ('application','pdf')}.get(suffix, ('application','octet-stream'))
        message.add_attachment(path.read_bytes(), maintype=mime[0], subtype=mime[1], filename=path.name)
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=35) as smtp:
        smtp.login(os.environ['GMAIL_USER'], os.environ['GMAIL_APP_PASSWORD'])
        smtp.send_message(message)

def alert_body(a, shot_ok):
    shot = 'لقطة الشاشة مرفقة' if shot_ok else 'تعذّر تصوير الصفحة؛ احتُفظ بالرابط وسُجل العطل'
    link_note = ('تنبيه: هذا رابط من مجمع Google News، وليس رابط الناشر الأصلي المؤكد.\n'
                 if a.get('link_type') == 'aggregator' else '')
    return (f"تنبيه رصد إعلامي تجريبي | RASD V1\n\n"
            f"العنوان: {a['title']}\nالمصدر: {a['source']}\n"
            f"وقت النشر كما ورد بالمصدر: {a.get('published') or 'غير متاح'}\n"
            f"وقت الاكتشاف (UTC): {a['first_seen']}\n"
            f"الرابط: {a['url']}\n{link_note}الصورة: {shot}\n\n"
            "تنبيه آلي؛ لا يُعد اعتمادًا للخبر أو لجهة نشره.\n")
