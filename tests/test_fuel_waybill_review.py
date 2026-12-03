"""Accounting regressions: contradictory evidence must not close a month."""
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from openpyxl import load_workbook
from server import initialize, connect, change
import automation
import operations
import writeoff


class FuelWaybillReviewTests(unittest.TestCase):
    month="2026-10"

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"ogm.sqlite3"
        initialize(self.path)
        self.c=connect(self.path)
        change(self.c,"employees",{"last_name":"Тест","first_name":"Водитель"})
        change(self.c,"vehicles",{"make":"Test","model":"Car","plate":"A123AA","employee_id":1,"fuel_type":"Дизель","summer":10,"winter":12})
        for i in range(1,4):
            operations.save_waybill(self.c,{"vehicle_id":1,"employee_id":1,"number":str(i),"day":f"2026-10-0{i}",
                "odo_first":900+100*i,"odo_last":1000+100*i,"fuel_first":60-10*i,"fuel_last":50-10*i})
        self.payload={"input_mode":"waybills","start":50,"end":20,"odo_first":1000,"odo_last":1300,
            "first_ref":"1","last_ref":"3","first_date":"2026-10-01","last_date":"2026-10-03",
            "capacity":60,"season":"summer","summer_norm":10,"winter_norm":12,
            "fuel_reviewed":True,"fuel_review_reason":"Проверено отсутствие заправок"}

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def save(self,**changes):
        p={**self.payload,**changes}
        revision=writeoff.stored(self.c,self.month,1)[1]
        writeoff.save(self.c,{"month":self.month,"vehicle_id":1,"revision":revision,"reason":"Сверка","payload":p})

    def update_sheet(self,ident,**values):
        sheet=dict(self.c.execute("SELECT * FROM waybills WHERE id=?",(ident,)).fetchone())
        operations.save_waybill(self.c,{**sheet,**values})

    def test_boundaries_and_dates_must_match_before_closure(self):
        self.save()
        self.assertTrue(automation.readiness(self.c,self.month)["ready"])
        changes={"start":49,"end":19,"odo_first":999,"odo_last":1301,
            "first_ref":"2","last_ref":"2","first_date":"2026-10-02","last_date":"2026-10-02"}
        for key,value in changes.items():
            with self.subTest(field=key):
                self.save(**{key:value})
                check=automation.readiness(self.c,self.month)
                self.assertFalse(check["ready"])
                self.assertTrue(any("не совпадает" in s for s in check["rows"][0]["blocked"]))
                with self.assertRaises(ValueError):writeoff.month_action(self.c,self.month,"close","Проверка")
        self.save()
        self.assertTrue(automation.readiness(self.c,self.month)["ready"])

    def test_internal_odometer_errors_and_documented_correction(self):
        self.save()
        # A gap is hidden by the otherwise matching monthly first/last readings.
        self.update_sheet(2,odo_first=1110)
        check=automation.readiness(self.c,self.month)
        self.assertFalse(check["ready"])
        self.assertTrue(any("Разрыв одометра" in s for s in check["rows"][0]["blocked"]))
        self.save(km_override=290,km_reason="Проверенный пробег по представленным листам, акт № 1")
        check=automation.readiness(self.c,self.month)
        self.assertTrue(check["ready"])
        self.assertTrue(any("Разрыв одометра" in s for s in check["rows"][0]["warnings"]))
        # Even a mileage correction cannot allow overlapping recorded trips.
        self.update_sheet(2,odo_first=1090)
        self.assertFalse(automation.readiness(self.c,self.month)["ready"])
        self.update_sheet(2,odo_first=1250)
        self.save()
        self.assertFalse(automation.readiness(self.c,self.month)["ready"])
        self.assertIsNone(operations.waybill_register(self.c,self.month)["vehicles"][0]["km"])
        self.assertNotIn("odo_first",operations.suggestion(self.c,self.month,1,{})["fields"])

    def test_same_day_is_not_automatically_ordered(self):
        self.update_sheet(2,day="2026-10-01")
        self.save()
        self.assertFalse(automation.readiness(self.c,self.month)["ready"])
        suggested=operations.suggestion(self.c,self.month,1,{})
        for key in ("first_ref","last_ref","odo_first","odo_last","start","end"):
            self.assertNotIn(key,suggested["fields"])
        self.assertIsNone(suggested["review"]["km"])

    def test_missing_readings_are_not_zero_and_fuel_gap_is_review_only(self):
        self.save()
        self.update_sheet(2,fuel_first=45)
        check=automation.readiness(self.c,self.month)
        self.assertTrue(check["ready"])
        self.assertTrue(any("Остатки между листами" in s for s in check["rows"][0]["warnings"]))
        self.update_sheet(2,odo_first=None)
        register=operations.waybill_register(self.c,self.month)
        self.assertIsNone(register["rows"][1]["km"])
        self.assertIsNone(register["vehicles"][0]["km"])
        self.assertFalse(automation.readiness(self.c,self.month)["ready"])
        self.save(km_override=300,km_reason="GPS-отчёт вместо отсутствующего показания")
        self.assertTrue(automation.readiness(self.c,self.month)["ready"])
        # Correcting mileage does not excuse a contradictory fuel balance.
        self.save(km_override=300,km_reason="GPS-отчёт",end=19)
        self.assertFalse(automation.readiness(self.c,self.month)["ready"])

    def test_monthly_entry_without_registry_remains_supported(self):
        for i in range(1,4):operations.save_waybill(self.c,{"id":i,"action":"archive"})
        self.save(input_mode="monthly",first_ref="",last_ref="",first_date="",last_date="")
        self.assertTrue(automation.readiness(self.c,self.month)["ready"])
        self.assertEqual(operations.waybill_register(self.c,self.month)["rows"],[])

    def test_closed_review_is_frozen_and_registry_is_locked(self):
        self.save()
        writeoff.month_action(self.c,self.month,"close","Сверено")
        saved=writeoff.report(self.c,self.month)
        self.assertEqual(saved["rows"][0]["waybill_review"]["km"],300)
        self.assertTrue(operations.waybill_register(self.c,self.month)["closed"])
        with self.assertRaises(ValueError):self.update_sheet(2,odo_last=1150)
        with self.assertRaises(ValueError):operations.save_waybill(self.c,{"id":2,"action":"archive"})
        # Prove reads of a closed snapshot do not reinterpret the live register.
        with self.c:self.c.execute("UPDATE waybills SET odo_last=1150 WHERE id=2")
        self.assertEqual(writeoff.report(self.c,self.month),saved)
        self.assertTrue(automation.readiness(self.c,self.month)["ready"])
        legacy=json.loads(self.c.execute("SELECT snapshot FROM writeoff_closures").fetchone()[0])
        legacy["rows"][0].pop("waybill_review")
        with self.c:self.c.execute("UPDATE writeoff_closures SET snapshot=?",(json.dumps(legacy),))
        self.assertTrue(automation.readiness(self.c,self.month)["ready"])

    def test_manual_sources_preserve_legacy_and_do_not_mix_fuel_or_transfers(self):
        def op(liters,source=None,kind="in",fuel_type="Дизель"):
            value={"date":"2026-10-02","kind":kind,"liters":liters,"fuel_type":fuel_type,
                "organization":"Поставщик","document":"Чек / акт","confirmed":True}
            if source is not None:value["source"]=source
            return value
        manual=[op(10,"cash"),op(20,"supplier"),op(5),op(3,"cash","out"),op(99,"cash",fuel_type="Бензин")]
        self.save(manual=manual)
        row=writeoff.report(self.c,self.month)["rows"][0]
        self.assertEqual(row["result"]["manual_sources"],{"cash":10,"supplier":20,"other":5})
        self.assertEqual((row["result"]["manual_in"],row["result"]["manual_out"],row["result"]["actual"]),(35,3,62))
        self.assertEqual(row["payload"]["manual"][2]["source"],"other")
        writeoff.save_batch(self.c,{"month":self.month,"entries":[{"vehicle_id":1,"revision":1,"values":{"end":20}}]})
        self.assertEqual(writeoff.report(self.c,self.month)["rows"][0]["result"]["manual_sources"],row["result"]["manual_sources"])
        book=load_workbook(BytesIO(writeoff.export(self.c,self.month)))
        detail=book["Операции вручную"]
        self.assertEqual([detail.cell(i,10).value for i in range(2,6)],
            ["Наличные","Сторонняя организация","Прочее / источник не указан","Слив / передача"])
        book.close()

    def test_invalid_manual_source_cannot_partially_save(self):
        self.save()
        manual={"date":"2026-10-02","kind":"in","liters":10,"fuel_type":"Дизель","source":"supplier","document":"Акт","confirmed":True}
        with self.assertRaisesRegex(ValueError,"организац"):self.save(manual=[manual])
        for source in ("card",None,[],{}):
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError,"источник"):self.save(manual=[{**manual,"source":source}])
        self.assertEqual(writeoff.stored(self.c,self.month,1)[1],1)
        self.assertEqual(writeoff.stored(self.c,self.month,1)[0]["manual"],[])
