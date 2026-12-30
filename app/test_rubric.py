"""Run with python app/test_rubric.py. All writes are in a temporary project."""
import csv
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from docx import Document
from analysis_tools import digest, identify, checks
from rubric import Book,Handler,BASE

class RubricTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/"project"
        self.root.mkdir()
        config=self.root/"app"
        config.mkdir()
        self.profile={"surname":"Примеров","group":"ТЕСТ-01"}
        (config/"profile.json").write_text(json.dumps(self.profile),encoding="utf-8")
        rules=json.loads((BASE/"catalog.example.json").read_text(encoding="utf-8"))
        # Generated in a temporary directory. No real student records.
        for key in ["19","33","34"]:
            rules["sources"][key]=dict(path=key+".docx",sha="0"*64,sub="T",kind="Задание",note="Тест")
        for code,sub,num,stage in [("m1","M",1,"Принято"),("m2","M",2,"Образец"),
                                  ("group","P",None,"Принято"),("t5","T",5,"Принято"),("i2","I",2,"Сверить")]:
            w=dict(id=code,sub=sub,num=num,title="Тест "+code,teacher="Тест",stage=stage,
                   check="Тестирование",basis="Тест",req="Тест",refs=[])
            if stage=="Принято":w.update(locked=True,accepted="Да")
            if code=="t5":w.update(refs=["19"],audit="t5")
            rules["work"].append(w)
        (config/"catalog.json").write_text(json.dumps(rules),encoding="utf-8")
        self.b=Book(self.root)
        self.b.scan()
    def change(self,op="record",**kw):
        return self.b.update(dict(version=self.b.model["version"],op=op,**kw))
    def test_verified_pdf_is_not_an_upload(self):
        config=self.root/"app"/"catalog.json"
        rules=json.loads(config.read_text(encoding="utf-8"))
        path=self.root/"report.pdf"
        path.write_bytes(b"%PDF-1.4\n%%EOF")
        rules["sources"]["result"]=dict(path=path.name,sha=digest(path),sub="M",kind="Отчёт",note="Тест")
        work=next(w for w in rules["work"] if w["id"]=="m2")
        work.update(finalPdf="result",assembled={"stage":"Собрано","check":"Итоговая версия"})
        config.write_text(json.dumps(rules),encoding="utf-8")
        self.b=Book(self.root)
        self.b.scan()
        self.assertEqual(self.w("m2")["stage"],"Собрано")
        self.assertEqual(self.w("m2")["ready"],"Да")
        self.assertEqual(self.w("m2")["refs"][0],"result")
        self.assertEqual(self.w("m2")["upload"],"Неизвестно")
        self.assertEqual(self.w("m2")["accepted"],"Неизвестно")
        path.write_bytes(b"%PDF-1.4\nchanged\n%%EOF")
        self.b.scan()
        self.assertEqual(self.w("m2")["stage"],"Образец")
        self.assertEqual(self.w("m2")["ready"],"Неизвестно")
    def w(self,key):
        return next(x for x in self.b.model["work"] if x["id"]==key)
    def incoming(self,name="Мой отчёт.docx",who="Примеров И.И.",text=""):
        f=self.root/"Входящие"/name
        doc=Document()
        doc.add_paragraph("Моделирование автоматизированных систем управления")
        doc.add_paragraph("Отчёт №2")
        doc.add_paragraph("Выполнил студент группы ТЕСТ-01 "+who)
        doc.add_paragraph("Проверил Преподаватель")
        doc.add_paragraph(text)
        doc.save(f)
        self.b.scan()
        return next(k for k,p in self.b.files.items() if p==f),f
    def test_empty_clone(self):
        clean=self.root.parent/"empty"
        clean.mkdir()
        (clean/"README.md").write_text("docs",encoding="utf-8")
        book=Book(clean)
        book.scan()
        self.assertFalse(book.model["work"])
        self.assertFalse(book.model["new"])
        self.assertFalse(book.model["log"])
        self.assertFalse(book.files)
        self.assertEqual((clean/"README.md").read_text(encoding="utf-8"),"docs")
        book.update(dict(version=book.model["version"],op="work",title="ЛР №3",sub="M",req="Тест"))
        self.assertEqual(book.model["work"][0]["num"],3)
        self.assertFalse(book.files)
    def test_no_profile_does_not_infer_authorship(self):
        info=identify("test.docx",["Отчёт №1. Выполнил студент группы ТЕСТ-01 Примеров"],self.b.subjects)
        self.assertEqual(info["kind"],"Сверить автора")
        self.assertFalse(info["candidate"])
    def test_seed(self):
        self.assertEqual({w["id"] for w in self.b.model["work"] if w.get("locked")},{"group","m1","t5"})
        self.assertEqual(self.w("m2")["stage"],"Образец")
        self.assertFalse(any(w["upload"]=="Да" for w in self.b.model["work"]))
        self.assertTrue(all(set(w["refs"])<=self.b.sources.keys() for w in self.b.model["work"]))
    def test_protect(self):
        before=self.b.statefile.read_bytes()
        with self.assertRaises(ValueError):self.change(id="m1",stage="Сдано",accepted="Нет")
        self.assertEqual(self.b.statefile.read_bytes(),before)
        self.assertEqual(self.w("m1")["accepted"],"Да")
    def test_persistence(self):
        self.change(id="group",upload="Да",memo="Подтверждено в тесте")
        self.assertNotEqual(self.b.model["focus"]["id"],"group")
        self.b=Book(self.root)
        self.b.scan()
        self.assertEqual(self.w("group")["upload"],"Да")
        self.assertEqual(self.w("group")["ready"],"Неизвестно")
        self.assertEqual(self.w("group")["accepted"],"Да")
        self.assertEqual(self.b.model["log"][0]["id"],"group")
    def test_stale(self):
        old=self.b.model["version"]
        self.change(id="i2",stage="В работе")
        with self.assertRaises(ValueError):self.b.update(dict(id="i2",version=old,op="record",stage="Образец"))
        self.assertEqual(self.w("i2")["stage"],"В работе")
    def test_sample(self):
        key,path=self.incoming(who="Другой А.А.")
        self.assertEqual(self.b.sources[key]["kind"],"Образец")
        self.change(op="bind",id="m2",key=key)
        self.assertNotIn(key,self.w("m2")["allowed"])
        with self.assertRaises(ValueError):self.change(op="pack",id="m2",keys=[key])
    def test_mixed(self):
        sample=["Отчёт №1 МАСУ Выполнил студент группы ТЕСТ-01 Примеров И.И.",
                "Отчёт №2 МАСУ Выполнил студент группы ТЕСТ-01 Другой А.А."]
        self.assertEqual(identify("report.pdf",sample,self.b.subjects,self.profile)["kind"],"Разные авторы")
    def test_associate_pack(self):
        key,path=self.incoming()
        self.assertIn(key,self.w("m2")["suggestions"])
        self.assertEqual(self.w("m2")["accepted"],"Неизвестно")
        self.assertEqual(self.b.sources[key]["kind"],"Личный файл")
        self.assertIn(key,self.b.model["new"])
        before=digest(path)
        self.change(op="bind",id="m2",key=key)
        self.assertNotIn(key,self.b.model["new"])
        with self.assertRaises(ValueError):self.change(op="pack",id="m2",keys=[key])
        self.change(id="m2",stage="Готово",ready="Да")
        self.change(op="pack",id="m2",keys=[key])
        pack=self.w("m2")["pack"]
        self.assertTrue(pack["ready"])
        self.assertEqual(self.w("m2")["upload"],"Неизвестно")
        self.assertEqual(self.w("m2")["accepted"],"Неизвестно")
        self.assertEqual(digest(path),before)
        copy=self.root/pack["entries"][0]["path"]
        self.assertEqual(digest(copy),before)
        path.write_bytes(b"replacement")
        self.b.scan()
        self.assertIn(key,self.w("m2")["unavailable"])
        self.assertFalse(self.w("m2")["pack"]["ready"])
        self.assertEqual(digest(copy),before)
        self.assertTrue(self.b.model["new"])
    def test_duplicates(self):
        key,path=self.incoming("a.docx")
        (path.parent/"b.docx").write_bytes(path.read_bytes())
        self.b.scan()
        self.assertEqual(len(self.b.model["new"]),1)
        self.assertEqual(sum(bool(x.get("dup")) for x in self.b.sources.values()),1)
        self.assertFalse(self.b.scan())
    def test_existing_duplicates(self):
        for key in ["33","34"]:
            record=self.b.rules["sources"][key]
            path=self.root/record["path"]
            path.write_bytes(b"same contents")
            record["sha"]=digest(path)
        self.b.base_sha={digest(path):"34"}
        self.b.scan()
        self.assertEqual(sum(bool(x.get("dup")) for x in self.b.sources.values()),1)
        self.assertFalse(self.b.model["new"])
    def test_scan_requires_owner_confirmation(self):
        path=self.root/"Входящие"/"Титул подписанный.png"
        path.write_bytes(b"test-fixture")
        self.b.scan()
        key=self.b.model["new"][0]
        self.change(op="bind",id="group",key=key)
        self.assertNotIn(key,self.w("group")["allowed"])
        self.change(op="bind",id="group",key=key,verified="yes")
        self.assertIn(key,self.w("group")["allowed"])
        self.assertEqual(self.w("group")["upload"],"Неизвестно")
        self.assertEqual(self.w("group")["accepted"],"Да")
        self.change(op="bind",id="",key=key)
        self.assertNotIn(key,self.w("group")["allowed"])
    def test_foreign_cannot_be_confirmed(self):
        key,path=self.incoming(who="Другой А.А.")
        with self.assertRaises(ValueError):self.change(op="bind",id="m2",key=key,verified="yes")
        self.assertEqual(self.w("m2")["bound"],[])
    def test_known_assignment_changed(self):
        path=self.root/self.b.rules["sources"]["19"]["path"]
        doc=Document()
        doc.add_paragraph("Отчёт № 5 Технические средства автоматизации")
        doc.save(path)
        self.b.scan()
        w=self.w("t5")
        self.assertIn("19",w["unavailable"])
        self.assertEqual(w["accepted"],"Да")
        self.assertIn(self.b.model["new"][0],w["suggestions"])
        self.assertIn("пересчёт скрыт",w["numbers"])
    def test_incomplete_and_duplicate_version(self):
        k1,_=self.incoming("a.docx",text="Первый вариант")
        k2,_=self.incoming("b.docx",text="Другой вариант")
        for key in [k1,k2]:self.change(op="bind",id="m2",key=key)
        self.change(id="m2",ready="Да")
        with self.assertRaises(ValueError):self.change(op="pack",id="m2",keys=[k1,k2])
        with self.assertRaises(ValueError):self.change(op="pack",id="m2",keys=[])
    def test_schedule(self):
        path=self.root/"Входящие"/"Расписание.ics"
        path.write_text("BEGIN:VCALENDAR\nDTSTART:20300101T100000\nSUMMARY:Экзамен МАСУ\nEND:VCALENDAR",encoding="utf-8")
        self.b.scan()
        key=self.b.model["new"][0]
        self.assertEqual(self.b.sources[key]["kind"],"Расписание")
        self.assertEqual(self.b.sources[key]["sub"],"M")
        self.assertTrue(self.b.sources[key]["hints"])
    def test_bad_input(self):
        p=self.root/"Входящие"/"bad.pdf"
        p.write_bytes(b"broken")
        self.b.scan()
        self.assertTrue(self.b.model["new"])
        self.assertEqual(self.b.sources[self.b.model["new"][0]]["kind"],"Проверить")
        self.assertEqual(p.read_bytes(),b"broken")
    def test_checks(self):
        path=self.root/"app"/"checks.json"
        self.assertEqual(checks(path),{})
        data=dict(t5=[[1,10,10,10,10,0,0,0,0,0,0],[1,10,10,.35,.35,3.5,3.5],[1,10,1.8,18]],
                  air=[[2,0,0],[1,1,-.693]],water=[[2,0,0],[-1,1,-.693]],ambient_air=0,ambient_water=0,
                  gps=[["a",10,20,3]])
        path.write_text(json.dumps(data),encoding="utf-8")
        c=checks(path)
        self.assertIn("6 деталеопераций",c["gps"])
        self.assertIn("1 из 1",c["t5"])
        self.assertIn("1,44",c["t6"])
        self.assertIn("1 из 2",c["t6"])
    def test_export(self):
        self.change(op="work",title="=DANGEROUS",req="</script><script>1</script>",teacher="",sub="new",subject="Тест")
        self.assertNotIn("</script><script>1",(self.root/"RUBRIC.html").read_text("utf-8"))
        with (self.b.data/"Реестр.csv").open("r",encoding="utf-8-sig",newline="") as stream:
            rows=list(csv.reader(stream,delimiter=";"))
            self.assertEqual(rows[-1][2],"'=DANGEROUS")
            self.assertEqual(rows[-1][1],"Тест")
    def test_http(self):
        # Pass real HTTP request bytes to the handler without requiring a network socket.
        server=SimpleNamespace(book=self.b,server_port=15471,token="test-only")
        def request(path,method="GET",headers=None,data=None):
            h={"Host":"127.0.0.1:15471",**(headers or {})}
            body=(data or "").encode()
            h["Content-Length"]=str(len(body))
            packet=(method+" "+path+" HTTP/1.1\r\n"+"".join(f"{k}: {v}\r\n" for k,v in h.items())+"\r\n").encode()+body
            buf=io.BytesIO()
            class Stream:
                def makefile(self,*args):return io.BytesIO(packet)
                def sendall(self,b):buf.write(b)
            Handler(Stream(),("127.0.0.1",5001),server)
            header,result=buf.getvalue().split(b"\r\n\r\n",1)
            return int(header.split()[1]),result
        self.assertEqual(request("/")[0],200)
        self.assertEqual(request("/file/../app/catalog.json")[0],404)
        self.assertEqual(request("/data",headers={"Host":"outside.example"})[0],403)
        self.assertEqual(request("/save","POST")[0],403)
        body=json.dumps(dict(version=self.b.model["version"],op="record",id="m1",upload="Да"))
        h={"Origin":f"http://127.0.0.1:{server.server_port}","X-Rubric":server.token,"Content-Type":"application/json"}
        self.assertEqual(request("/save","POST",h,body)[0],200)
        self.assertEqual(self.w("m1")["upload"],"Да")
        self.assertEqual(request("/upload","POST",h,body)[0],403)
if __name__=="__main__":unittest.main(verbosity=2)
