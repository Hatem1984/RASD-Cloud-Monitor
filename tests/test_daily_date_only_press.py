"""Date-only policy and atomic delivery checks; no network or SMTP."""
import hashlib
import tempfile
import unittest
from datetime import date,datetime,timezone
from pathlib import Path
from unittest.mock import Mock, patch
from daily_date_only_press import (verified_day,original_url,rss_candidates,
    validate_capture,append_section,reserve_daily,accept_daily,collect)
from monitor import article_id
from docx import Document
from PIL import Image
from cloud_proof_report import word_images_match_capture_digests
URL="https://www.vetogate.com/5783118"
TITLE="وزارة التخطيط تستعرض برنامج التحول الاقتصادي"
NOW=datetime(2026,12,4,20,tzinfo=timezone.utc)
DAY=date(2026,12,4)
E={"canonical":[URL],"og_urls":[URL],"meta":["2026-12-04T19:00:00Z"],"ld":["2026-12-04T16:00:00Z"]}
KEY="a"*24
RECIPIENT="fixture@example.invalid"
def state():
    return {"schema_version":2,"approved_recipient_sha256":hashlib.sha256(RECIPIENT.encode()).hexdigest(),"entries":{}}
def row():
    return {"id":article_id(URL),"url":URL,"headline":TITLE,"source":"فيتو","published_date_cairo":"2026-12-04","publication_time_status":"UNVERIFIED_HOUR"}
class Policy(unittest.TestCase):
    def test_same_day_conflicting_hour_accepted_without_fake_time(self):
        self.assertEqual(verified_day(E,URL),DAY)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"proof.jpg"
            Image.new("RGB",(800,500),"white").save(path)
            result={"ok":True,"actual_url":URL,"original_headline":TITLE,"date_only_evidence":E,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}
            r=validate_capture(URL,TITLE,result,path,DAY,NOW)
            self.assertEqual(r["publication_time_status"],"UNVERIFIED_HOUR")
            self.assertNotIn("published_at_cairo",r)
            self.assertNotIn("published",r)
    def test_cross_day_bad_identity_unzoned_missing_hold(self):
        for changes in ({"ld":["2026-12-03T16:00:00Z"]},{"ld":["2026-12-04T16:00:00"]},{"ld":[]},{"canonical":["https://evil.invalid/"]},{"og_urls":[]}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                verified_day({**E,**changes},URL)
        for url in (URL+"?x=1",URL.replace("https:","http:"),URL.replace("vetogate.com","vetogate.com.evil.invalid")):
            with self.assertRaises(ValueError):original_url(url)
    def test_word_preserves_base_and_only_displays_date(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);base=root/"base.docx";doc=Document();doc.add_paragraph("BASE");doc.save(base)
            image=root/"proof.jpg";Image.new("RGB",(800,500),"white").save(image)
            r={**row(),"image_path":str(image),"sha256":hashlib.sha256(image.read_bytes()).hexdigest()}
            out=append_section(base,root,[r],"VERIFIED",DAY)
            p=Document(out)
            text=" ".join(x.text for x in p.paragraphs)
            self.assertIn("BASE",text)
            self.assertIn("2026-12-04",text)
            self.assertIn("الساعة غير مؤكدة",text)
            self.assertNotIn("00:00",text)
            self.assertTrue(word_images_match_capture_digests(out,[{"status":"verified","sha256":r["sha256"]}]))
    def test_atomic_reserve_and_accept_same_message(self):
        s=state();ledger=Mock();ledger.read.return_value=(s,"sha1")
        self.assertEqual(reserve_daily(ledger,KEY,RECIPIENT,[row()]),"reserved")
        updated,sha=ledger.write.call_args.args
        self.assertEqual(sha,"sha1")
        self.assertEqual(set(updated["entries"]),{KEY,article_id(URL)})
        self.assertTrue(all(v["status"]=="reserved" for v in updated["entries"].values()))
        self.assertEqual(updated["entries"][article_id(URL)]["kind"],"daily_date_only_item")
        ledger.read.return_value=(updated,"sha2")
        accept_daily(ledger,KEY,[row()],"<rasd-fixture@gmail.com>")
        final,sha=ledger.write.call_args.args
        self.assertTrue(all(v["status"]=="smtp_accepted" for v in final["entries"].values()))
        self.assertEqual(len({v["message_id"] for v in final["entries"].values()}),1)
        self.assertEqual(reserve_daily(ledger,KEY,RECIPIENT,[row()]),"not_reserved")
    def test_article_already_reserved_blocks_without_write(self):
        s=state();s["entries"][article_id(URL)]={"status":"reserved","reserved_at":"fixture"}
        ledger=Mock();ledger.read.return_value=(s,"sha")
        with self.assertRaisesRegex(RuntimeError,"date_only_reservation_conflict"):
            reserve_daily(ledger,KEY,RECIPIENT,[row()])
        ledger.write.assert_not_called()
    def test_already_seen_article_no_capture(self):
        rss=('<rss><channel><item><title>'+TITLE+'</title><link>'+URL+'</link></item></channel></rss>').encode()
        s=state();s["entries"][article_id(URL)]={"status":"reserved"}
        capture=Mock()
        out,status=collect({"max_feed_bytes":1500000,"keywords":["وزارة التخطيط"]},s,Path("."),DAY,NOW,fetch=lambda *_:rss,capture=capture)
        self.assertEqual(out,[]);capture.assert_not_called()

    @patch("scheduled_rasd.prepare_report_pair", new=lambda path: (b"fixture-word", b"%PDF-fixture"))
    def test_real_daily_branch_one_mock_mail_and_atomic_keys(self):
        from unittest.mock import patch
        import os
        import scheduled_rasd as rasd
        with tempfile.TemporaryDirectory() as d:
            image=Path(d)/"proof.jpg"
            Image.new("RGB",(800,500),"white").save(image)
            r={**row(),"image_path":str(image),"sha256":hashlib.sha256(image.read_bytes()).hexdigest()}
            current=[state(),"initial"]
            ledger=Mock()
            ledger.read.side_effect=lambda:tuple(current)
            def write(s,sha):
                self.assertEqual(sha,current[1]);current[:]=[s,sha+"x"]
            ledger.write.side_effect=write
            def send(doc,**kwargs):
                self.assertEqual(len(Document(doc).inline_shapes),1)
                self.assertIn("قسم أخبار إضافية",kwargs["subject"])
                self.assertIn("دون ساعة مؤكدة",kwargs["body_text"])
                self.assertTrue(all(x["status"]=="reserved" for x in current[0]["entries"].values()))
                return "<rasd-fixture@gmail.com>"
            with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"schedule","RASD_DAILY_OFFICIAL_APPEND_ENABLED":"false"}),patch.object(rasd,"require_github_scheduler"),patch.object(rasd,"scheduled_phase",return_value="rollup"),patch.object(rasd,"protected_credentials",return_value=("fixture-sender@example.invalid",RECIPIENT,"fixture",ledger)),patch.object(rasd,"news_for_rollup",return_value=[]),patch("daily_date_only_press.collect",return_value=([r],"VERIFIED")) as discovery,patch.object(rasd,"send_one_word",side_effect=send) as smtp:
                result=rasd.run_scheduled("rollup",NOW)
                repeated=rasd.run_scheduled("rollup",NOW)
            self.assertEqual(result["date_only_section_items"],1)
            self.assertEqual(result["items"],0)
            self.assertEqual(repeated["status"],"rollup_already_smtp_accepted_unconfirmed_inbox")
            smtp.assert_called_once();discovery.assert_called_once()
            self.assertEqual(len(current[0]["entries"]),2)
            self.assertTrue(all(e["status"]=="smtp_accepted" for e in current[0]["entries"].values()))
            ledger.reserve.assert_not_called()
            ledger.mark_smtp_accepted.assert_not_called()
