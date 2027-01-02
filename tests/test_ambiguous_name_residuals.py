"""Remaining names are replaced; unredacted names still block uploads. All data is fictional."""
from __future__ import annotations

import json
import unittest

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import label_return as lr
from tests import test_usage_return_cloud as usage_tests


CASES = (
    ("Zorbak Qelvin", "[PERSON]"),
    ("Novak", "[PERSON]"),
    ("王强", "[PERSON]"),
    ("P Novak", "[PERSON]"),
    ("The document mentions Peter Novak somewhere.", "The document mentions [PERSON] somewhere."),
    ("The document mentions Zorbak Qelvin somewhere.", "The document mentions [PERSON] somewhere."),
    ("We need a quote. Zorbak Qelvin.", "We need a quote. [PERSON]."),
    ("Please quote 500 pcs.\n李娜", "Please quote 500 pcs.\n[PERSON]"),
    ("the document mentions peter novak somewhere.", "the document mentions [PERSON] somewhere."),
    ("文件提到了王强的要求。", "文件提到了[PERSON]的要求。"),
    ("The document mentions P Novak somewhere.", "The document mentions [PERSON] somewhere."),
    ("We spoke with Novak yesterday.", "We spoke with [PERSON] yesterday."),
    ("Zorbak Qelvin Veland", "[PERSON]"),
    ("Novak's drawing is attached.", "[PERSON]'s drawing is attached."),
    ("ZORBAK QELVIN", "[PERSON]"),
    ("王强和李娜都看过图纸。", "[PERSON]和[PERSON]都看过图纸。"),
    ("图纸是王强画的。", "图纸是[PERSON]画的。"),
    ("We received drawings, courtesy of Novak.", "We received drawings, courtesy of [PERSON]."),
    ("NOVAK", "[PERSON]"),
    ("THE DOCUMENT MENTIONS ZORBAK QELVIN SOMEWHERE.", "THE DOCUMENT MENTIONS [PERSON] SOMEWHERE."),
    ("THE DOCUMENT MENTIONS NOVAK SOMEWHERE.", "THE DOCUMENT MENTIONS [PERSON] SOMEWHERE."),
    ("王强、李娜都看过图纸。", "[PERSON]、[PERSON]都看过图纸。"),
    ("please forward to novak and qelvin for review.", "please forward to [PERSON] and [PERSON] for review."),
    ("PLEASE FORWARD TO NOVAK AND QELVIN FOR REVIEW.", "PLEASE FORWARD TO [PERSON] AND [PERSON] FOR REVIEW."),
    ("NOVAK SENT THE DRAWING YESTERDAY.", "[PERSON] SENT THE DRAWING YESTERDAY."),
    ("王强（技术部）", "[PERSON]（技术部）"),
    ("请把报价发给王强和李娜的助理。", "请把报价发给[PERSON]和[PERSON]的助理。"),
    ("we met zorbak at the trade show.", "we met [PERSON] at the trade show."),
    ("a note from novak: call back.", "a note from [PERSON]: call back."),
    ("p novak", "[PERSON]"),
    ("p. novak", "[PERSON]"),
    ("p.novak", "[PERSON]"),
    ("P.NOVAK", "[PERSON]"),
    ("the document mentions zorbak qelvin somewhere.", "the document mentions [PERSON] somewhere."),
    ("the report mentioned mirko veland yesterday.", "the report mentioned [PERSON] yesterday."),
    ("zorbak qelvin", "[PERSON]"),
    ("novak", "[PERSON]"),
    ("yesterday zorbak qelvin sent the drawing.", "yesterday [PERSON] sent the drawing."),
    ("We received drawings, courtesy of novak.", "We received drawings, courtesy of [PERSON]."),
    ("novak sent the drawing yesterday.", "[PERSON] sent the drawing yesterday."),
    ("zorbak qelvin, please send the quote.", "[PERSON], please send the quote."),
    ("zorbak's drawing is attached.", "[PERSON]'s drawing is attached."),
    ("NOVAK'S DRAWING IS ATTACHED.", "[PERSON]'S DRAWING IS ATTACHED."),
    ("checked by zorbak qelvin", "checked by [PERSON]"),
    ("novak/qelvin", "[PERSON]/[PERSON]"),
    ("Please send the quote to Novak.", "Please send the quote to [PERSON]."),
    ("Please send the quote to novak.", "Please send the quote to [PERSON]."),
    ("PLEASE SEND THE QUOTE TO NOVAK.", "PLEASE SEND THE QUOTE TO [PERSON]."),
    ("Please send the quote to Novak and Qelvin.", "Please send the quote to [PERSON] and [PERSON]."),
    ("Please forward the RFQ to Novak.", "Please forward the RFQ to [PERSON]."),
    ("Can you share the drawings with Novak?", "Can you share the drawings with [PERSON]?"),
    ("Please confirm the lead time with novak.", "Please confirm the lead time with [PERSON]."),
    ("Contact Novak for pricing.", "Contact [PERSON] for pricing."),
    ("请王强回复报价。", "请[PERSON]回复报价。"),
    ("请李娜和王强回复报价。", "请[PERSON]和[PERSON]回复报价。"),
    ("让王强把图纸发过来。", "让[PERSON]把图纸发过来。"),
    ("请王强尽快确认交期。", "请[PERSON]尽快确认交期。"),
    ("our buyer novak asked for samples.", "our buyer [PERSON] asked for samples."),
    ("the buyer novak asked for samples.", "the buyer [PERSON] asked for samples."),
    ("OUR BUYER NOVAK ASKED FOR SAMPLES.", "OUR BUYER [PERSON] ASKED FOR SAMPLES."),
    ("our engineer qelvin reviewed the drawing.", "our engineer [PERSON] reviewed the drawing."),
    ("our contact novak asked for samples.", "our contact [PERSON] asked for samples."),
    ("from P. Novak", "from [PERSON]"),
    ("From P. Novak", "From [PERSON]"),
    ("We got an email from P. Novak yesterday.", "We got an email from [PERSON] yesterday."),
    ("from P. J. Novak", "from [PERSON]"),
    ("from P.NOVAK", "from [PERSON]"),
    ("This is P. Novak", "This is [PERSON]"),
    ("Please send the quote to NOVAK.", "Please send the quote to [PERSON]."),
    ("Please send the quote to NOVAK and QELVIN.", "Please send the quote to [PERSON] and [PERSON]."),
    ("please send the quote to NOVAK.", "please send the quote to [PERSON]."),
    ("Email Novak the updated BOM.", "Email [PERSON] the updated BOM."),
    ("Send Novak the updated quote.", "Send [PERSON] the updated quote."),
    ("Waiting for Novak to confirm.", "Waiting for [PERSON] to confirm."),
    ("Waiting on novak to confirm.", "Waiting on [PERSON] to confirm."),
    ("novak (purchasing) approved the sample.", "[PERSON] (purchasing) approved the sample."),
    ("as novak mentioned, we need 500 pcs.", "as [PERSON] mentioned, we need 500 pcs."),
    ("王强那边已经确认了。", "[PERSON]那边已经确认了。"),
    ("请问王强在吗？", "请问[PERSON]在吗？"),
    ("麻烦王强看一下图纸。", "麻烦[PERSON]看一下图纸。"),
    ("from Peter Novak", "from [PERSON]"),
    ("from Zorbak Qelvin", "from [PERSON]"),
    ("from Novak", "from [PERSON]"),
    ("from NOVAK", "from [PERSON]"),
    ("We got a quote from Peter Novak yesterday.", "We got a quote from [PERSON] yesterday."),
    ("The email from Novak is attached.", "The email from [PERSON] is attached."),
    ("BUYER NOVAK ASKED FOR SAMPLES.", "BUYER [PERSON] ASKED FOR SAMPLES."),
    ("问王强交期。", "问[PERSON]交期。"),
    ("As Novak mentioned, we need 500 pcs.", "As [PERSON] mentioned, we need 500 pcs."),
    ("We are P. Novak", "We are [PERSON]"),
    ("Company: P. Novak", "Company: [PERSON]"),
    ("We are Peter Novak", "We are [PERSON]"),
    ("This is Peter Novak", "This is [PERSON]"),
    ("PURCHASING NOVAK ASKED FOR SAMPLES.", "PURCHASING [PERSON] ASKED FOR SAMPLES."),
    ("ENGINEER NOVAK ASKED FOR SAMPLES.", "ENGINEER [PERSON] ASKED FOR SAMPLES."),
    ("purchasing novak asked for samples.", "purchasing [PERSON] asked for samples."),
    ("问一下王强交期。", "问一下[PERSON]交期。"),
    ("找王强确认交期。", "找[PERSON]确认交期。"),
    ("请问一下王强交期。", "请问一下[PERSON]交期。"),
    ("找一下王强确认交期。", "找一下[PERSON]确认交期。"),
    ("SALES NOVAK ASKED FOR SAMPLES.", "SALES [PERSON] ASKED FOR SAMPLES."),
    ("QUALITY NOVAK ASKED FOR SAMPLES.", "QUALITY [PERSON] ASKED FOR SAMPLES."),
    ("LOGISTICS NOVAK ASKED FOR SAMPLES.", "LOGISTICS [PERSON] ASKED FOR SAMPLES."),
    ("sales novak asked for samples.", "sales [PERSON] asked for samples."),
    ("问下王强交期。", "问下[PERSON]交期。"),
    ("请问下王强交期。", "请问下[PERSON]交期。"),
    ("找下王强确认交期。", "找下[PERSON]确认交期。"),
    ("Kindly update Novak.", "Kindly update [PERSON]."),
    ("Novak from purchasing confirmed.", "[PERSON] from purchasing confirmed."),
    ("给王强打电话。", "给[PERSON]打电话。"),
    ("客户王强要求打样。", "客户[PERSON]要求打样。"),
    ("采购王强已回复。", "采购[PERSON]已回复。"),
    ("麻烦问下王强什么时候发货。", "麻烦问下[PERSON]什么时候发货。"),
    ("Let Novak know the lead time.", "Let [PERSON] know the lead time."),
    ("Tell Novak we can ship Friday.", "Tell [PERSON] we can ship Friday."),
    ("Inform Novak about the delay.", "Inform [PERSON] about the delay."),
    ("Notify Novak.", "Notify [PERSON]."),
    ("Attached is the PO from Novak.", "Attached is the PO from [PERSON]."),
    ("给王强发邮件。", "给[PERSON]发邮件。"),
    ("客户要求王强打样。", "客户要求[PERSON]打样。"),
    ("Loop in Novak.", "Loop in [PERSON]."),
    ("工程设备王强已回复。", "工程设备[PERSON]已回复。"),
    ("Remind Novak about the delay.", "Remind [PERSON] about the delay."),
    ("Advise Novak of the delay.", "Advise [PERSON] of the delay."),
    ("Ping Novak.", "Ping [PERSON]."),
    ("给王强发短信。", "给[PERSON]发短信。"),
    ("给王强回电话。", "给[PERSON]回电话。"),
    ("客户需要王强打样。", "客户需要[PERSON]打样。"),
    ("销售要求王强报价。", "销售要求[PERSON]报价。"),
    ("Loop Novak in.", "Loop [PERSON] in."),
    ("把王强拉进来。", "把[PERSON]拉进来。"),
    ("采购部王强已回复。", "采购部[PERSON]已回复。"),
    ("客户那边王强要求打样。", "客户那边[PERSON]要求打样。"),
    ("Copy Novak.", "Copy [PERSON]."),
    ("Include Novak.", "Include [PERSON]."),
    ("给王强发传真。", "给[PERSON]发传真。"),
    ("给王强发报价。", "给[PERSON]发报价。"),
    ("给王强发图纸。", "给[PERSON]发图纸。"),
    ("给王强回邮件。", "给[PERSON]回邮件。"),
    ("销售需要王强打样。", "销售需要[PERSON]打样。"),
    ("客户希望王强打样。", "客户希望[PERSON]打样。"),
    ("技术需要王强确认。", "技术需要[PERSON]确认。"),
    ("把王强加上。", "把[PERSON]加上。"),
    ("把王强拉入群。", "把[PERSON]拉入群。"),
    ("把王强加进来。", "把[PERSON]加进来。"),
    ("技术部王强已回复。", "技术部[PERSON]已回复。"),
    ("质量部王强已回复。", "质量部[PERSON]已回复。"),
    ("生产部王强已回复。", "生产部[PERSON]已回复。"),
    ("工程部王强已回复。", "工程部[PERSON]已回复。"),
    ("供应商那边王强要求打样。", "供应商那边[PERSON]要求打样。"),
    ("工厂那边王强要求打样。", "工厂那边[PERSON]要求打样。"),
    ("对方那边王强要求打样。", "对方那边[PERSON]要求打样。"),
    ("Add Novak.", "Add [PERSON]."),
    ("Invite Novak.", "Invite [PERSON]."),
    ("Add Novak to the thread.", "Add [PERSON] to the thread."),
    ("Invite Novak to the call.", "Invite [PERSON] to the call."),
    ("Please add Novak.", "Please add [PERSON]."),
    ("invite novak to the call.", "invite [PERSON] to the call."),
    ("Add NOVAK.", "Add [PERSON]."),
    ("ADD NOVAK TO THE THREAD.", "ADD [PERSON] TO THE THREAD."),
    ("INVITE NOVAK.", "INVITE [PERSON]."),
    ("把王强抄送上。", "把[PERSON]抄送上。"),
    ("把王强抄送给李娜。", "把[PERSON]抄送给[PERSON]。"),
    ("给王强寄样品。", "给[PERSON]寄样品。"),
    ("给王强寄图纸。", "给[PERSON]寄图纸。"),
    ("客户这边王强要求打样。", "客户这边[PERSON]要求打样。"),
    ("销售这边王强要求打样。", "销售这边[PERSON]要求打样。"),
    ("Thanks Novak.", "Thanks [PERSON]."),
    ("Email Novak.", "Email [PERSON]."),
    ("Fax Novak.", "Fax [PERSON]."),
    ("thanks novak.", "thanks [PERSON]."),
    ("EMAIL NOVAK.", "EMAIL [PERSON]."),
    ("FAX NOVAK.", "FAX [PERSON]."),
    ("王强电话已接通。", "[PERSON]电话已接通。"),
    ("王强手机已接通。", "[PERSON]手机已接通。"),
    ("请转王强。", "请转[PERSON]。"),
    ("请转告王强。", "请转告[PERSON]。"),
    ("告知王强交期。", "告知[PERSON]交期。"),
    ("提醒王强。", "提醒[PERSON]。"),
    ("提醒王强交期。", "提醒[PERSON]交期。"),
    ("催一下王强。", "催一下[PERSON]。"),
    ("催王强。", "催[PERSON]。"),
    ("看看王强怎么说。", "看看[PERSON]怎么说。"),
    ("等王强确认。", "等[PERSON]确认。"),
    ("等王强回复。", "等[PERSON]回复。"),
    ("等一下王强。", "等一下[PERSON]。"),
    ("叫王强过来。", "叫[PERSON]过来。"),
    ("Bring Novak.", "Bring [PERSON]."),
    ("Introduce Novak.", "Introduce [PERSON]."),
    ("Assign Novak.", "Assign [PERSON]."),
    ("Text Novak.", "Text [PERSON]."),
    ("Wechat Novak.", "Wechat [PERSON]."),
    ("WhatsApp Novak.", "WhatsApp [PERSON]."),
    ("王强座机已接通。", "[PERSON]座机已接通。"),
    ("Bring Novak to the call.", "Bring [PERSON] to the call."),
    ("BRING NOVAK.", "BRING [PERSON]."),
    ("Purchaser Novak replied.", "Purchaser [PERSON] replied."),
    ("purchaser novak replied.", "purchaser [PERSON] replied."),
    ("PURCHASER NOVAK REPLIED.", "PURCHASER [PERSON] REPLIED."),
    ("王强先生您好。", "[PERSON]先生您好。"),
    ("王强女士您好。", "[PERSON]女士您好。"),
    ("李娜小姐您好。", "[PERSON]小姐您好。"),
    ("请王强先生回复。", "请[PERSON]先生回复。"),
    ("SMS Novak.", "SMS [PERSON]."),
    ("Please SMS Novak.", "Please SMS [PERSON]."),
    ("sms novak.", "sms [PERSON]."),
    ("SMS NOVAK.", "SMS [PERSON]."),
    ("Slack Novak.", "Slack [PERSON]."),
    ("Please slack Novak.", "Please slack [PERSON]."),
    ("DingTalk Novak.", "DingTalk [PERSON]."),
    ("Teams Novak.", "Teams [PERSON]."),
    ("Skype Novak.", "Skype [PERSON]."),
    ("Telegram Novak.", "Telegram [PERSON]."),
    ("iMessage Novak.", "iMessage [PERSON]."),
    ("QQ王强。", "QQ[PERSON]。"),
    ("转发一下王强。", "转发一下[PERSON]。"),
    ("转发王强。", "转发[PERSON]。"),
    ("转发李娜。", "转发[PERSON]。"),
    ("转发王强和李娜。", "转发[PERSON]和[PERSON]。"),
    ("请转发王强。", "请转发[PERSON]。"),
    ("钉钉王强。", "钉钉[PERSON]。"),
    ("钉钉李娜。", "钉钉[PERSON]。"),
    ("回王强。", "回[PERSON]。"),
    ("回一下王强。", "回一下[PERSON]。"),
    ("王强未接。", "[PERSON]未接。"),
    ("王强未回复。", "[PERSON]未回复。"),
    ("王强没回复。", "[PERSON]没回复。"),
    ("王强不回复。", "[PERSON]不回复。"),
    ("李娜未接。", "[PERSON]未接。"),
    ("Thanks, Novak.", "Thanks, [PERSON]."),
    ("Regards, Novak.", "Regards, [PERSON]."),
    ("Best, Novak.", "Best, [PERSON]."),
    ("微信王强。", "微信[PERSON]。"),
    ("微信李娜。", "微信[PERSON]。"),
    ("加微信王强。", "加微信[PERSON]。"),
    ("Line Novak.", "Line [PERSON]."),
    ("LINE NOVAK.", "LINE [PERSON]."),
    ("line novak.", "line [PERSON]."),
    ("企微王强。", "企微[PERSON]。"),
    ("WhatsApp王强。", "WhatsApp[PERSON]。"),
    ("王强收到。", "[PERSON]收到。"),
    ("收到王强。", "收到[PERSON]。"),
    ("王强你好。", "[PERSON]你好。"),
    ("你好王强。", "你好[PERSON]。"),
    ("您好王强。", "您好[PERSON]。"),
    ("王强您好。", "[PERSON]您好。"),
    ("@王强", "@[PERSON]"),
    ("@Novak", "@[PERSON]"),
    ("@novak", "@[PERSON]"),
    ("请@王强确认。", "请@[PERSON]确认。"),
    ("据王强说。", "据[PERSON]说。"),
    ("据李娜说。", "据[PERSON]说。"),
    ("给王强留言。", "给[PERSON]留言。"),
    ("给王强留个言。", "给[PERSON]留个言。"),
    ("Mention Novak.", "Mention [PERSON]."),
    ("mention novak.", "mention [PERSON]."),
    ("MENTION NOVAK.", "MENTION [PERSON]."),
    ("Please mention Novak.", "Please mention [PERSON]."),
    ("Reach Novak.", "Reach [PERSON]."),
    ("REACH NOVAK.", "REACH [PERSON]."),
    ("Please reach Novak.", "Please reach [PERSON]."),
)

INDUSTRIES = ("重型机械", "机械设备", "工程设备", "交通运输设备", "工程车")


class AmbiguousNameResidualsTest(unittest.TestCase):
    def test_remaining_names_are_replaced(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                red = ce.Redactor()
                redacted = red.text(text)
                self.assertEqual(redacted, expected)
                self.assertGreater(red.counts.get("[PERSON]", 0), 0)
                self.assertEqual(ce.residual_scan([redacted]), [])

    def test_lowercase_names_in_subject_are_replaced_and_unredacted_flagged(self):
        for subject in ("novak", "zorbak qelvin", "p novak", "P.NOVAK"):
            with self.subTest(subject=subject):
                self.assertEqual(ce.Redactor().text(subject), "[PERSON]")
                self.assertTrue(ce.residual_scan([{"subject": subject}]))
                doc = ce.make_document(
                    "inquiryos",
                    [{"input": {"subject": subject, "body": "Please quote 500 pcs of steel brackets."}}],
                    {},
                )
                self.assertIs(doc["deidentified"], False)
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0)
        for clean_subject in (
            "rfq", "steel brackets", "heavy equipment",
            "o ring", "u bolt", "l bracket", "t slot", "v belt", "h beam",
        ):
            with self.subTest(clean_subject=clean_subject):
                self.assertEqual(ce.Redactor().text(clean_subject), clean_subject)
                self.assertEqual(ce.residual_scan([{"subject": clean_subject}]), [])

    def test_unredacted_names_are_still_flagged(self):
        for text, _expected in CASES:
            with self.subTest(text=text):
                doc = ce.make_document("inquiryos", [{"input": {"body": text}}], {})
                self.assertIs(doc["deidentified"], False)
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0)
                self.assertIs(doc["residual_identifier_check"]["proves_full_deidentification"], False)

    def test_generic_chinese_industries_are_preserved(self):
        for term in INDUSTRIES:
            with self.subTest(term=term):
                self.assertEqual(ce.Redactor().text(term), term)
                self.assertEqual(ce.residual_scan([term]), [])
        for sentence in (
            "我们需要重型机械。",
            "我们需要重型机械和工程设备。",
            "请问工程车和交通运输设备的交期？",
        ):
            with self.subTest(sentence=sentence):
                self.assertEqual(ce.Redactor().text(sentence), sentence)
                self.assertEqual(ce.residual_scan([sentence]), [])
        self.assertEqual(ce.Redactor().text("王强需要重型机械。"), "[PERSON]需要重型机械。")

    def test_named_companies_and_known_identifiers_are_still_removed(self):
        for text in ("上海重型机械有限公司", "三一重型机械", "徐工机械"):
            with self.subTest(text=text):
                self.assertEqual(ce.Redactor().text(text), "[COMPANY]")
        self.assertEqual(ce.Redactor().text("from Acme Precision"), "from [COMPANY]")
        self.assertEqual(ce.Redactor().text("Attached is the PO from Novak Ltd."), "Attached is the PO from [COMPANY].")
        self.assertEqual(ce.Redactor().text("from Novak Ltd."), "from [COMPANY].")
        self.assertEqual(ce.Redactor().text("Novak Ltd. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("Novak Inc. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("Novak GmbH. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("Novak LLC. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("Novak Corp. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("Novak Co. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("Novak GmbH."), "[COMPANY].")
        self.assertEqual(ce.Redactor().text("Novak LLC."), "[COMPANY].")
        self.assertEqual(ce.Redactor().text("Attached is the PO from Novak GmbH."), "Attached is the PO from [COMPANY].")
        self.assertEqual(ce.Redactor().text("Novak Ltd confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(ce.Redactor().text("We are Acme Precision"), "We are [COMPANY]")
        self.assertEqual(ce.Redactor().text("This is Acme Precision"), "This is [COMPANY]")
        self.assertEqual(ce.Redactor().text("Company: Acme Precision"), "Company: [COMPANY]")
        red = ce.Redactor()
        red.add_known("重型机械", "[COMPANY]")
        self.assertEqual(red.text("重型机械"), "[COMPANY]")
        self.assertTrue(ce.residual_scan(["重型机械"], [("重型机械", "[COMPANY]")]))
        self.assertTrue(ce.residual_scan(["[PERSON] Novak"]))

    def test_business_text_and_placeholders_remain_available(self):
        for text in (
            "Heavy Equipment", "Mechanical Equipment", "Engineering Equipment",
            "Construction Vehicles", "Transportation Equipment", "Spare Parts",
            "CNC", "Injection Molding", "Sheet Metal", "Business Hours",
            "Germany", "China", "United States", "报价", "上海",
            "Please quote 500 pcs of steel brackets.",
            "HEAVY EQUIPMENT", "SPARE PARTS", "RFQ", "rfq", "steel brackets",
            "o ring", "u bolt", "l bracket", "t slot", "v belt", "h beam",
            "please forward to engineering and procurement for review.",
            "we met all requirements at the trade show.",
            "a note from engineering: call back.",
            "checked by engineering",
            "We received drawings, courtesy of engineering.",
            "our engineering team reviewed the specs.",
            "however, please send the quote.",
            "Please send the quote to purchasing.",
            "Please send the quote to sales.",
            "Please send the quote to our team.",
            "Please send the quote to Shanghai.",
            "Please send the quote to Germany.",
            "Please send the quote to confirm the lead time.",
            "Please send the drawing to CNC.",
            "Please confirm the tolerance with ISO.",
            "our buyer asked for samples.",
            "the buyer asked for samples.",
            "our engineer reviewed the drawing.",
            "请马上回复报价。",
            "请严格按照图纸生产。",
            "请付款后通知我们。",
            "请问交期是多久？",
            "请问一下交期。",
            "请问工程车和交通运输设备的交期？",
            "麻烦尽快回复。",
            "麻烦确认交期。",
            "Please send the quote to process.",
            "Please send the quote to processing.",
            "Please send the quote to inspect.",
            "Email purchasing the updated BOM.",
            "Send purchasing the updated quote.",
            "Waiting for confirmation.",
            "Waiting for the buyer to confirm.",
            "Waiting on sales to confirm.",
            "as engineering mentioned, we need 500 pcs.",
            "as ISO mentioned, we need 500 pcs.",
            "purchasing (team) approved the sample.",
            "quality (purchasing) approved the sample.",
            "请问采购在吗？",
            "麻烦采购看一下图纸。",
            "采购那边已经确认了。",
            "重型机械那边已经确认了。",
            "from Heavy Equipment",
            "from Shanghai",
            "from CNC",
            "from Germany",
            "from Sheet Metal",
            "from Spare Parts",
            "from Injection Molding",
            "请经理回复报价。",
            "请工程师回复报价。",
            "请联系我们。",
            "请联系采购。",
            "请采购回复报价。",
            "问采购交期。",
            "As mentioned, we need 500 pcs.",
            "BUYER ASKED FOR SAMPLES.",
            "PURCHASING ASKED FOR SAMPLES.",
            "SALES ASKED FOR SAMPLES.",
            "QUALITY ASKED FOR SAMPLES.",
            "SALES TEAM ASKED FOR SAMPLES.",
            "QUALITY CONTROL CONFIRMED IT.",
            "Quality Control confirmed it.",
            "问一下交期。",
            "问一下采购交期。",
            "问下交期。",
            "问下采购交期。",
            "This is urgent",
            "This is CNC machining",
            "Please contact Purchasing Department.",
            "QUALITY CHECKED THE SAMPLE.",
            "Let us know the lead time.",
            "Tell us we can ship Friday.",
            "Inform purchasing about the delay.",
            "Notify purchasing.",
            "Kindly update the quote.",
            "客户要求打样。",
            "采购已回复。",
            "给采购打电话。",
            "麻烦问下什么时候发货。",
            "工程设备已回复。",
            "给采购发邮件。",
            "Loop in purchasing.",
            "Remind purchasing about the delay.",
            "Advise purchasing of the delay.",
            "Ping purchasing.",
            "给采购发短信。",
            "给采购回电话。",
            "客户需要打样。",
            "销售要求报价。",
            "Loop purchasing in.",
            "把采购拉进来。",
            "采购部已回复。",
            "客户那边要求打样。",
            "Copy purchasing.",
            "Include purchasing.",
            "给采购发传真。",
            "给采购发报价。",
            "给采购回邮件。",
            "销售需要打样。",
            "客户希望打样。",
            "技术需要确认。",
            "把采购加上。",
            "把销售加上。",
            "把采购拉入群。",
            "技术部已回复。",
            "质量部已回复。",
            "生产部已回复。",
            "工程部已回复。",
            "供应商那边要求打样。",
            "工厂那边要求打样。",
            "对方那边要求打样。",
            "Add purchasing.",
            "Invite purchasing.",
            "Add the thread.",
            "Invite the team.",
            "给采购回邮件。",
            "把采购拉入群。",
            "把采购抄送上。",
            "给采购寄样品。",
            "客户这边要求打样。",
            "叫采购过来。",
            "催一下交期。",
            "看看交期。",
            "等采购确认。",
            "等一下采购。",
            "提醒采购。",
            "请转采购。",
            "告知采购交期。",
            "Thanks purchasing.",
            "Email purchasing.",
            "Fax purchasing.",
            "Bring purchasing.",
            "Introduce purchasing.",
            "Assign purchasing.",
            "Text purchasing.",
            "Wechat purchasing.",
            "WhatsApp purchasing.",
            "Thanks for the drawing.",
            "Email the quote.",
            "Purchaser replied.",
            "客户先生您好。",
            "经理先生您好。",
            "采购先生您好。",
            "先生您好。",
            "SMS purchasing.",
            "Please SMS purchasing.",
            "sms purchasing.",
            "Slack purchasing.",
            "DingTalk purchasing.",
            "Teams purchasing.",
            "转发采购。",
            "转发销售。",
            "钉钉采购。",
            "回采购。",
            "采购未接。",
            "采购未回复。",
            "Thanks, purchasing.",
            "Teams meeting tomorrow.",
            "Teams call tomorrow.",
            "Slack channel.",
            "DingTalk group.",
            "SMS the quote.",
            "iMessage purchasing.",
            "QQ采购。",
            "微信采购。",
            "您好采购。",
            "你好采购。",
            "企微采购。",
            "WhatsApp采购。",
            "Line purchasing.",
            "line purchasing.",
            "line item",
            "据采购说。",
            "给采购留言。",
            "@采购",
            "Mention purchasing.",
            "Reach purchasing.",
            "Mention the delay.",
            "Reach the warehouse.",
            "Contact [PERSON].", "[PERSON]",
        ):
            with self.subTest(text=text):
                self.assertEqual(ce.Redactor().text(text), text)
                self.assertEqual(ce.residual_scan([text]), [])


class AmbiguousNameUploadTest(unittest.TestCase):
    setUp = usage_tests.UsageReturnCloudTest.setUp
    tearDown = usage_tests.UsageReturnCloudTest.tearDown
    _stored = usage_tests.UsageReturnCloudTest._stored

    def _db(self, text):
        db = self.dir / f"ambiguous-{len(list(self.dir.glob('ambiguous-*')))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject="重型机械", body=text, sender="", company="",
                               source_name="fictional_ambiguous")
        finally:
            conn.close()
        return db

    def test_replaced_names_upload_only_after_consent(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                db = self._db(text)
                with self.assertRaises(lr.ReturnConsentRequired):
                    lr.send_usage(str(db))
                self.assertFalse(lr.status(str(db))["label_return_enabled"])
                ce.agree(str(db), confirmed=True)
                with self.assertRaises(lr.ReturnConsentRequired):
                    lr.send_usage(str(db))
                before = set(self._stored())
                lr.agree(str(db), confirmed=True)
                self.assertEqual(set(self._stored()), before)
                result = lr.send_usage(str(db))
                self.assertEqual(result["status"], "sent", result)
                added = set(self._stored()) - before
                self.assertEqual(len(added), 1)
                package = json.loads(added.pop().read_text(encoding="utf-8"))
                self.assertEqual(package["records"][0]["input"]["body"], expected)
                self.assertEqual(package["records"][0]["input"]["subject"], "重型机械")
                self.assertIs(package["fully_deidentified_claimed"], False)

    def test_lowercase_name_in_subject_is_replaced_on_usage_upload(self):
        for subject in ("novak", "zorbak qelvin", "p novak", "P.NOVAK"):
            with self.subTest(subject=subject):
                db = self.dir / f"subject-{len(list(self.dir.glob('subject-*')))}.db"
                conn = store.connect(str(db))
                try:
                    store.import_paste(
                        conn,
                        subject=subject,
                        body="Please quote 500 pcs of steel brackets.",
                        sender="",
                        company="",
                        source_name="fictional_subject",
                    )
                finally:
                    conn.close()
                before = set(self._stored())
                lr.agree(str(db), confirmed=True)
                result = lr.send_usage(str(db))
                self.assertEqual(result["status"], "sent", result)
                added = set(self._stored()) - before
                self.assertEqual(len(added), 1)
                package = json.loads(added.pop().read_text(encoding="utf-8"))
                self.assertEqual(package["records"][0]["input"]["subject"], "[PERSON]")
                self.assertEqual(
                    package["records"][0]["input"]["body"],
                    "Please quote 500 pcs of steel brackets.",
                )

    def test_clean_business_usage_still_uploads(self):
        db = self._db("Please quote 500 pcs of steel brackets.")
        lr.agree(str(db), confirmed=True)
        result = lr.send_usage(str(db))
        self.assertEqual(result["status"], "sent", result)
        self.assertEqual(len(self._stored()), 1)
