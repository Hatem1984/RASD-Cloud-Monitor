"""The synthetic Word preview is not subject to publisher-only production filtering."""
from docx import Document
from rasd.preview import generate_preview

def test_synthetic_report_preview_is_generated_without_email_or_network(tmp_path, monkeypatch):
    from rasd import preview
    # Separate fixture-only path: cannot call the real delivery function.
    from rasd import transport
    monkeypatch.setattr(transport, 'deliver',
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError('unexpected mail')))
    docx, pdf = generate_preview(tmp_path, with_pdf=False)
    assert docx.exists() and docx.stat().st_size > 20000
    assert pdf is None
    doc = Document(docx)
    body = '\n'.join(p.text for p in doc.paragraphs)
    assert 'SYNTHETIC FIXTURE' in body
    assert '[TEST ONLY]' in body
    assert 'غير معتمد' in body
