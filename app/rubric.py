"""RUBRIC. Локальный реестр, никаких запросов к сайтам или редактирования учебных файлов."""
from __future__ import annotations
import argparse
import copy
import hashlib
import csv
import datetime as dt
import io
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import urllib.parse as url
import uuid
import webbrowser
from analysis_tools import analyze,checks,digest,BASE

ROOT=BASE.parent
OMSK=dt.timezone(dt.timedelta(hours=6))
def now():return dt.datetime.now(OMSK)
def stamp():return now().isoformat(timespec="seconds")
def read_json(p):return json.loads(p.read_text(encoding="utf-8-sig"))
def as_json(o):return json.dumps(o,ensure_ascii=False,separators=(",",":"))
def save(path,data):
    if path.is_symlink():raise ValueError("Недопустимая ссылка на файл")
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,suffix=".tmp")
    try:
        with os.fdopen(fd,"w",encoding="utf-8",newline="") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)
def same_disk_folder(base,subdir):
    result=base/subdir
    if not result.resolve().is_relative_to(base.resolve()):
        raise ValueError("Папка находится за пределами проекта")
    result.mkdir(parents=True,exist_ok=True)
    return result
def validate(cond,reason="Проверь данные карточки"):
    if not cond: raise ValueError(reason)
def clean(value,limit=1200):
    validate(isinstance(value,str) and len(value)<=limit)
    return value.replace("\x00","").strip()
def mk_link(path):
    return url.quote(path,safe="/.-_")
def islink(p):
    return p.is_symlink() or (hasattr(p,"is_junction") and p.is_junction())
STAGES=["Уточнить","Не начато","В работе","Сверить","Проверить","Собрано","Готово","Сдано","Принято","Справочно","Образец","Событие","Перенесено"]
ANSWER=["Неизвестно","Да","Нет","Не требуется"]
IGNORED={"app","данные","комплекты","__pycache__","node_modules","venv","dist","target","build"}
EXT={".docx",".pdf",".txt",".md",".xlsx",".csv",".pptx",".jpg",".png",".jpeg",".webp",".tiff",".doc",".xls",".ppt",".odt",".zip",".rar",".7z",".cdw",".dwg",".dxf",".ics",".heic",".rtf",".ods",".odp",".bmp",".odg",".svg",".mht",".html",".epub"}
class Book:
    def configuration(self):
        catalog=self.root/"app"/"catalog.json"
        if not catalog.is_file():catalog=BASE/"catalog.example.json"
        profile=self.root/"app"/"profile.json"
        checksfile=self.root/"app"/"checks.json"
        revision=tuple((p,p.stat().st_mtime_ns if p.is_file() else None) for p in (catalog,profile,checksfile))
        return catalog,profile,revision
    def load_config(self):
        catalog,profile,revision=self.configuration()
        rules=read_json(catalog)
        owner=read_json(profile) if profile.is_file() else {}
        self.scope={s["path"]:key for key,s in rules["sources"].items() if "path" in s}
        self.base_sha={s["sha"]:key for key,s in rules["sources"].items() if "sha" in s}
        self.rules=rules
        self.profile=owner
        self.rulesrev=revision
    def __init__(self,root=ROOT):
        self.root=Path(root).resolve()
        self.data=same_disk_folder(self.root,"Данные")
        self.packs=same_disk_folder(self.root,"Комплекты")
        for p in ["Входящие","Редакции"]:same_disk_folder(self.root,p)
        self.load_config()
        self.statefile=self.data/"статусы.json"
        if not self.statefile.exists():
            save(self.statefile,as_json(dict(log=[],extra=[],edits={},bound={},packages={})))
        self.cache={}
        f=self.data/"индекс.json"
        if f.exists():
            try:self.cache=read_json(f)
            except (OSError,ValueError):pass
        self.lock=threading.RLock()
        self.signature=None
        self.sources={}
        self.files={}
        self.model={}
        self.errors=""
    def paths(self):
        items={}
        for path,dirs,files in os.walk(self.root,followlinks=False):
            dirs[:]=[d for d in dirs if not d.startswith(".") and d.lower() not in IGNORED and not islink(Path(path)/d)]
            for name in files:
                p=Path(path)/name
                if name.startswith(("~$",".")) or p.suffix.lower() not in EXT or islink(p):continue
                if p.parent==self.root and name.lower() in {"agents.md","readme.md","сводка.md","rubric.html","requirements.txt"}:continue
                if p == self.root / "docs" / "index.html":continue
                if p.resolve().is_relative_to(self.root):items[p.relative_to(self.root).as_posix()]=p
        for rel in self.scope:
            if not rel.startswith("../"):continue
            p=self.root/rel
            if p.is_file() and not islink(p) and p.resolve().is_relative_to(self.root.parent/Path(rel).parts[1]):
                items[rel]=p
        return dict(sorted(items.items()))
    def scan(self,force=False):
        with self.lock:
            if self.rulesrev!=self.configuration()[2]:
                self.load_config()
                force=True
            paths=self.paths()
            stats={k:[st.st_mtime_ns,st.st_size] for k,p in paths.items() for st in [p.stat()]}
            sig=as_json([stats,self.statefile.stat().st_mtime_ns,now().date().isoformat()])
            if not force and sig==self.signature and not self.errors:return False
            state=read_json(self.statefile)
            subjects=copy.deepcopy(self.rules["subjects"])
            subjects.update(state.get("subjects",{}))
            sources=copy.deepcopy(self.rules["sources"])
            for i,s in sources.items():
                if s.get("path"):
                    s.update(name=Path(s["path"]).name,missing=True)
            files={};cache={};duplicates={}
            for rel,p in sorted(paths.items(),key=lambda pair:pair[0] not in self.scope):
                statskey=stats[rel]
                coded=self.scope.get(rel)
                cached=self.cache.get(rel,{})
                if statskey==cached.get("stat") and not force:sha=cached["sha"]
                else:sha=digest(p)
                item={"sha":sha,"stat":statskey}
                if coded and sha==sources[coded]["sha"]:
                    src=sources[coded];src.pop("missing",None)
                    key=coded
                else:
                    if coded:sources[coded]["changed"]=True
                    key="f"+__import__('hashlib').sha256((rel+"\0"+sha).encode()).hexdigest()[:18]
                    original=self.base_sha.get(sha)
                    if original and any(k in files and s.get("sha")==sha for k,s in sources.items()):
                        analysis={k:self.rules["sources"][original][k] for k in ["sub","kind","note"]}
                        analysis["dup"]=duplicates[sha]
                    else:
                        analysis=cached.get("analysis") if cached.get("sha")==sha and not force and not cached.get("analysis",{}).get("dup") else None
                        if not analysis:analysis=analyze(p,subjects,self.profile)
                    item["analysis"]=analysis
                    src=copy.deepcopy(analysis)
                    src.update(sha=sha,name=p.name,path=rel,fresh=True)
                    if coded:src.update(replaces=coded)
                    sources[key]=src
                if sha in duplicates and not src.get("dup"):
                    src["dup"]=duplicates[sha]
                duplicates.setdefault(sha,key)
                src.update(size=statskey[1],link=mk_link(rel))
                files[key]=p
                cache[rel]=item
            self.files=files
            self.sources=sources
            self.cache=cache
            self.state=state
            self.subjects=subjects
            self.refresh()
            save(self.data/"индекс.json",as_json(cache))
            self.signature=sig
            self.errors=""
            return True
    def refresh(self):
        sources=copy.deepcopy(self.sources)
        items=copy.deepcopy(self.rules["work"]+self.state["extra"])
        by_id={w["id"]:w for w in items}
        for w in items:
            wid=w["id"]
            # Only the catalogued file with the verified digest can set PDF readiness.
            final=w.get("finalPdf")
            if final and final in self.files and self.files[final].suffix.lower()==".pdf":
                w["ready"]="Да"
                for field in ("stage","basis","check","action","reason"):
                    if field in w.get("assembled",{}):w[field]=w["assembled"][field]
                w["refs"]=[final]+[key for key in w["refs"] if key!=final]
            w.pop("assembled",None)
            w.setdefault("action","")
            w.setdefault("accepted","Неизвестно")
            w.setdefault("upload","Не требуется" if w.get("exam") else "Неизвестно")
            w.setdefault("ready","Неизвестно")
            w.setdefault("memo","")
            w.setdefault("rank",99)
            w.setdefault("baseFiles",[])
            w.setdefault("due","")
            w.update(self.state["edits"].get(wid,{}))
            w.update(suggestions=[],bound=[],unavailable=[])
            for k in w["refs"]:
                if k not in sources or sources[k].get("missing"):w["unavailable"].append(k)
        for k,wid in self.state["bound"].items():
            if wid in by_id:
                w=by_id[wid]
                if k not in sources or sources[k].get("missing"):
                    w["unavailable"].append(k)
                else:
                    w["bound"].append(k)
                    if k not in w["refs"]:w["refs"].append(k)
                    sources[k]["linked"]=wid
                    sources[k]["verified"]=self.state.get("verified",{}).get(k)==wid
                    if sources[k]["sub"]=="U":sources[k]["sub"]=w["sub"]
            elif wid=="archive" and k in sources:sources[k]["reviewed"]=True
        for k,s in sources.items():
            if s.get("fresh"):s["manual"]=self.manual_allowed(k)
            if not s.get("fresh") or s.get("linked") or s.get("dup") or s.get("reviewed"):continue
            for w in items:
                if w["sub"]==s["sub"] and w.get("num") in s.get("nums",[]):
                    w["suggestions"].append(k)
            if s.get("replaces"):
                for w in items:
                    if s["replaces"] in w["refs"] and k not in w["suggestions"]:w["suggestions"].append(k)
        try:
            audit=checks(self.root/"app"/"checks.json")
        except (OSError,ValueError,TypeError,KeyError,IndexError,ArithmeticError):
            audit={}

        for w in items:
            if "audit" in w:
                w["numbers"]=audit.get(w["audit"],"Нет проверенных исходных данных для пересчёта.") if not w["unavailable"] else "Один из исходных файлов недоступен или изменился. Предыдущий пересчёт скрыт до сверки."
            w["pack"]=self.pack_info(w)
            w["packageLabel"]=w["ready"]
            if w["ready"]=="Неизвестно":
                if w["pack"]:w["packageLabel"]="На сверку" if not w["pack"].get("issue") else "Проверить"
                elif w.get("fileLabel"):w["packageLabel"]=w["fileLabel"]
                elif w["allowed"]:w["packageLabel"]="Есть файл"
            w["protected"]=bool(w.get("locked") or w["accepted"]=="Да")
        unseen=[k for k,s in sources.items() if s.get("fresh") and not any(s.get(n) for n in ("dup","linked","reviewed"))]
        focus=choose(items,unseen,sources)
        self.model=dict(sources=sources,subjects=self.subjects,work=items,focus=focus,new=unseen,
                        profile={k:self.profile.get(k,"") for k in ("name","group","university")},
                        log=self.state["log"][-100:][::-1],version=uuid.uuid4().hex,
                        updated=stamp(),stages=STAGES,answers=ANSWER)
        self.export()
    def commit(self,event):
        validate(self.statefile.stat().st_mtime_ns==json.loads(self.signature)[1],"Данные изменились. Обнови окно.")
        self.state["log"].append({"at":stamp(),**event})
        old=self.statefile.read_bytes()
        save(self.data/"статусы.bak.json",old.decode("utf-8-sig"))
        save(self.statefile,json.dumps(self.state,ensure_ascii=False,indent=2))
        self.signature=None
        self.scan()
    def update(self,fields):
        with self.lock:
            self.scan()
            validate(fields.get("version")==self.model["version"],"Список обновился. Открой карточку заново.")
            op=fields.get("op")
            current={w["id"]:w for w in self.model["work"]}
            wid=clean(fields.get("id",""),72)
            w=current.get(wid)
            if op=="record":
                validate(w is not None)
                record={k:clean(fields.get(k,w[k]),1600) for k in ("stage","accepted","upload","ready","memo","due")}
                validate(record["stage"] in STAGES and all(record[k] in ANSWER for k in ["accepted","upload","ready"]))
                validate(record["stage"]!="Принято" or record["accepted"]=="Да","Для этапа «Принято» подтверди приём.")
                if record["due"]:dt.date.fromisoformat(record["due"])
                if record["accepted"]=="Да":record["stage"]="Принято"
                validate(not w.get("locked") or record["accepted"]=="Да","Эта работа уже принята и защищена.")
                validate(not w.get("exam") or record["upload"]=="Не требуется")
                changes={k:[w[k],v] for k,v in record.items() if v!=w[k]}
                validate(changes,"Изменений нет.")
                self.state["edits"][wid]={**self.state["edits"].get(wid,{}),**record,"recorded":stamp()}
                self.commit(dict(id=wid,text="Личная отметка · "+w["title"],changes=changes))
            elif op=="bind":
                key=clean(fields.get("key",""),80);s=self.model["sources"].get(key)
                validate(s and s.get("fresh") and not s.get("dup"))
                validate(w or wid in ["archive",""],"Выбери работу.")
                verified=fields.get("verified")=="yes"
                if verified:
                    validate(w and not w.get("exam") and self.manual_allowed(key), "Для подтверждения выбери работу и личный отчёт или скан.")
                    validate(s.get("sub") in ("U",w["sub"]) and (not w.get("num") or not s.get("nums") or s["nums"]==[w["num"]]),"Не совпадает дисциплина или номер работы.")
                self.state["bound"][key]=wid
                self.state.setdefault("verified",{}).pop(key,None)
                if verified:self.state["verified"][key]=wid
                self.commit(dict(id=wid,text=s["name"]+" → "+(w["title"] if w else "Справочно" if wid else "На сверку")+(" · владелец сверил экземпляр" if verified else "")))
            elif op=="work":
                title=clean(fields.get("title",""),180);req=clean(fields.get("req",""))
                sub=clean(fields.get("sub",""),60);teacher=clean(fields.get("teacher",""),130)
                key=clean(fields.get("key",""),80)
                validate(title and req and (sub in self.subjects or sub=="new"),"Укажи название и основание.")
                if key:validate(key in self.sources)
                if sub=="new":
                    subject=clean(fields.get("subject",""),150);validate(subject,"Укажи дисциплину.")
                    sub="s"+uuid.uuid4().hex[:8]
                    self.state.setdefault("subjects",{})[sub]=dict(name=subject,abbr=subject[:14],teacher=teacher or "Не установлен",summary="Добавлено вручную",detail=req,refs=[key] if key else [])
                new="w"+uuid.uuid4().hex[:10]
                numbers=re.findall(r"(?:\bл\.?\s*р\.?|лабораторн\w* работ\w*)\s*(?:№|n|#|-)?\s*(\d{1,2})(?!\d)",title,re.I)
                number=int(numbers[0]) if len(numbers)==1 else None
                self.state["extra"].append(dict(num=number,id=new,title=title,req=req,sub=sub,teacher=teacher or "Уточнить",refs=[key] if key else [],
                     stage="Уточнить",check="Добавлено по личной записи "+stamp()[:10]+".",basis="Личная запись",
                     action=title,rank=10))
                if key and self.sources[key].get("fresh"):self.state["bound"][key]=new
                self.commit(dict(id=new,text="Добавлено · "+title))
            elif op=="pack":
                keys=fields.get("keys")
                validate(w and w["ready"]=="Да" and not w.get("exam"),"Сначала подтверди готовность комплекта.")
                validate(isinstance(keys,list) and 1<=len(keys)<=20 and all(isinstance(k,str) for k in keys))
                validate(len(set(keys))==len(keys) and all(k in self.allowed(w) for k in keys),"Сверь автора, источник и выбранную работу.")
                if w["baseFiles"]:
                    groups=w.get("requiredGroups",[[k] for k in w["baseFiles"]])
                    replacement=any(k in w["bound"] and self.state.get("verified",{}).get(k)==wid for k in keys)
                    validate(replacement or all(set(group).intersection(keys) for group in groups),
                             "Проверь, что выбраны все обязательные части или полная проверенная замена.")
                validate(not w.get("num") or len(keys)==1,"Выбери одну редакцию отчёта, чтобы не смешать версии.")
                info=self.make_pack(w,keys,True)
                self.state["packages"][wid]=info
                self.commit(dict(id=wid,text="Собраны локальные копии · "+w["title"]))
            else:raise ValueError("Команда не поддерживается.")
            return self.model
    def manual_allowed(self,k):
        s=self.sources[k]
        return bool(k in self.files and s.get("fresh") and not s.get("dup")
            and self.files[k].suffix.lower() in {".jpg",".webp",".jpeg",".png",".docx",".pdf"}
            and s["kind"] in {"Новый файл","Личный файл","Сверить автора"} and len(s.get("nums",[]))<=1)
    def allowed(self,w):
        def acceptable(k):
            s=self.sources.get(k,{})
            if k not in self.files or s.get("dup"):return False
            if k in w["baseFiles"]:return True
            if len(s.get("nums",[]))>1:return False
            if self.manual_allowed(k) and self.state.get("verified",{}).get(k)==w["id"]:return True
            return (s.get("kind")=="Личный файл" and s["sub"] in [w["sub"],"U"] and
                self.files[k].suffix.lower() in {".pdf",".docx"} and
                (not w.get("num") or s.get("nums")==[w["num"]]))
        return [k for k in w["baseFiles"]+w["bound"] if acceptable(k)]
    def make_pack(self,w,keys,confirmed=False):
        validate(re.fullmatch(r"[a-z0-9]+",w["id"]) is not None)
        files=[]
        for key in keys:
            p=self.files[key]; sha=self.sources[key]["sha"]
            validate(digest(p)==sha,"Файл изменился. Обнови реестр.")
            files.append((p,sha,key))
        def folder(name):return same_disk_folder(self.packs,name)
        if confirmed:
            parent=folder("К загрузке")
            dest=parent/(w["id"]+"-"+now().strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:5])
            dest.mkdir(exist_ok=False)
        else:
            dest=same_disk_folder(folder("На сверку"),w["id"])
        out=[]
        for i,(p,sha,key) in enumerate(files):
            name=(str(i+1).zfill(2)+"_" if len(files)>1 else "")+p.name
            to=dest/name
            validate(not islink(to) and to.resolve().is_relative_to(self.packs))
            if not to.exists():
                b=p.read_bytes()
                validate(hashlib.sha256(b).hexdigest()==sha)
                with to.open("xb") as f:f.write(b)
            validate(digest(to)==sha,"Копия отличается от источника и сохранена без изменений.")
            out.append(dict(path=to.relative_to(self.root).as_posix(),sha=sha,key=key))
        return dict(ready=confirmed,entries=out)
    def pack_info(self,w):
        w["allowed"]=[] if w.get("exam") else self.allowed(w)
        existing=copy.deepcopy(self.state["packages"].get(w["id"]))
        if not existing and w["baseFiles"] and all(k in self.files for k in w["baseFiles"]):
            try:existing=self.make_pack(w,w["baseFiles"])
            except (OSError,ValueError):return dict(issue="Сверь сохранённые копии. Автоматическая замена отключена.",entries=[])
        if existing:
            for a in existing["entries"]:
                p=self.root/a["path"]
                if not p.resolve().is_relative_to(self.packs) or not p.is_file() or a["key"] not in w["allowed"] or digest(p)!=a["sha"]:
                    existing.update(issue="Файл или источник изменился. Нужна повторная сверка.",ready=False)
                    break
            if w["ready"]!="Да":existing["ready"]=False
        return existing
    def export(self):
        d=self.model
        save(self.root/"RUBRIC.html",page(d,""))
        rows=io.StringIO()
        csvfile=csv.writer(rows,delimiter=";")
        csvfile.writerow(["ID","Дисциплина","Работа","Преподаватель","Основание","Состояние","Комплект готов","Принято","Загружено","Дата","Требования","Проверка","Источники","Примечание"])
        for w in d["work"]:
            refs=" | ".join(d["sources"][k]["name"] for k in w["refs"] if k in d["sources"])
            row=[w["id"],d["subjects"][w["sub"]]["name"],w["title"],w["teacher"],w["basis"],w["stage"],w["ready"],w["accepted"],w["upload"],w.get("when",w.get("due","")),w["req"],w["check"],refs,w["memo"]]
            csvfile.writerow(["'"+s if s.startswith(("=","+","-","@","\t","\r")) else s for s in row])
        save(self.data/"Реестр.csv","\ufeff"+rows.getvalue())
        focus=d["focus"]
        headline=f'# RUBRIC\n\n**{focus["title"]}**\n\n{focus["reason"]}\n\n'
        lines=[headline,'Открой [RUBRIC.cmd](RUBRIC.cmd) для работы с отметками и новыми файлами. [RUBRIC.html](RUBRIC.html) — последняя сохранённая сводка.\n\n',
            '## Работы с подтверждением приёма\n\n','| Работа | Преподаватель | Загрузка |\n|---|---|---|\n']
        for w in d["work"]:
            if w["accepted"]=="Да":lines.append('| '+w["title"].replace("|","/")+" | "+w["teacher"].replace("|","/")+" | "+w["upload"]+' |\n')
        lines+=['\n## Сессия по календарю\n\n']
        for w in d["work"]:
            if w.get("when"):
                lines.append('- '+dt.datetime.fromisoformat(w["when"]).strftime("%d.%m.%Y %H:%M")+" · "+w["title"]+" · "+d["sources"].get("cal"+w["sub"],{}).get("location","")+"\n")
        lines+=['\nВремя Омска. Состояние реестра на '+now().strftime("%d.%m.%Y в %H:%M")+'.\n\n[Как устроен проект](app/guide.md) · [Реестр CSV](Данные/Реестр.csv)\n']
        save(self.root/"Сводка.md","".join(lines))
def choose(items,new,sources):
    today=now().date()
    queue=[]
    for w in items:
        done=w["accepted"]=="Да"
        if w["stage"]=="Справочно" or (w["stage"]=="Перенесено" and not w.get("due")) or done and (w["upload"] in ("Да","Не требуется") or w.get("exam")):continue
        if w.get("exam") and w.get("when"):
            d=dt.datetime.fromisoformat(w["when"]).date()
            if d<today:continue
            if d<=today+dt.timedelta(days=3):
                queue.append((-10,d,w["id"],w["action"],w["req"]))
            else:queue.append((w["rank"],d,w["id"],w["action"],w["req"]))
            continue
        if w.get("exam") or w["stage"]=="Образец" and not w.get("bound"):continue
        d=dt.date.fromisoformat(w["due"]) if w["due"] else dt.date.max
        rank=w["rank"]
        if w["stage"]=="Перенесено" and d>today:continue
        if d<=today+dt.timedelta(days=3):rank=-5
        if done:
            title=w["action"] if w.get("locked") else "Сверить загрузку · "+w["title"]
            reason=w.get("reason") or "Приём подтверждён. Статус загрузки не установлен."
            if w["upload"]=="Нет":
                title="Проверить комплект · "+w["title"]
                reason="Отмечено, что загрузки ещё не было. "+("Комплект собран. Для отправки понадобится отдельное разрешение." if (w.get("pack") or {}).get("ready") else "Сверь выбранные файлы и требования преподавателя.")
                if (w.get("pack") or {}).get("ready"):rank=23
        elif w.get("bound") and w["stage"]=="Образец":
            title="Сверить новую версию · "+w["title"]
            reason="К карточке добавлен материал. Проверь титул и соответствие заданию."
        elif w["upload"]=="Да":title="Сверить приём · "+w["title"];reason="Загрузка отмечена отдельно, статус преподавателя неизвестен."
        else:
            title=w["action"] or "Уточнить · "+w["title"]
            reason=w.get("reason",w["check"])
        queue.append((rank,d,w["id"],title,reason))
    if new:queue.append((0,today,"@"+new[0],"Проверить новый материал",sources[new[0]]["name"]))
    if not items and not new:
        return dict(id="",title="Добавь первую работу",reason="Укажи задание и источник требований или положи документ в папку «Входящие».")
    if not queue:return dict(id="",title="Срочных действий в реестре нет",reason="Подтверждения и сроки можно посмотреть в карточках.")
    _,_,key,title,reason=min(queue)
    return dict(id=key,title=title,reason=reason)
def page(model,token):
    encoded=as_json(model).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    return (BASE/"panel.html").read_text(encoding="utf-8").replace("__SESSION__",token).replace("__MODEL__",encoded)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,status,body,mime="application/json; charset=utf-8",name=""):
        if isinstance(body,str):body=body.encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if name:self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+url.quote(name))
        self.end_headers()
        if body:self.wfile.write(body)
    def valid(self,post=False):
        host="127.0.0.1:"+str(self.server.server_port)
        if self.headers.get("Host")!=host or self.headers.get("Sec-Fetch-Site","") in ("cross-site","same-site"):return False
        return not post or (self.headers.get("Origin")=="http://"+host and self.headers.get("X-Rubric")==self.server.token)
    def do_GET(self):
        if not self.valid():return self.reply(403,"{}")
        b=self.server.book
        u=url.urlsplit(self.path)
        self.server.touched=time.monotonic()
        try:
            with b.lock:
                if u.path=="/":return self.reply(200,page(b.model,self.server.token),"text/html; charset=utf-8")
                if u.path=="/data":
                    if b.errors:return self.reply(409,as_json(dict(error=b.errors)))
                    if url.parse_qs(u.query).get("v")==[b.model["version"]]:return self.reply(204,"")
                    return self.reply(200,as_json(b.model))
                if u.path=="/export":
                    return self.reply(200,(b.data/"Реестр.csv").read_bytes(),"text/csv; charset=utf-8","Реестр.csv")
                path=None
                if u.path.startswith("/file/"):
                    key=u.path[6:];path=b.files.get(key)
                    if path and (islink(path) or digest(path)!=b.sources[key]["sha"]):return self.reply(409,"{}")
                if u.path.startswith("/pack/"):
                    _,_,key,i=u.path.split("/")
                    w=next(w for w in b.model["work"] if w["id"]==key and w.get("pack") and not w["pack"].get("issue"))
                    entry=w["pack"]["entries"][int(i)]
                    path=b.root/entry["path"]
                    if not path.resolve().is_relative_to(b.packs) or digest(path)!=entry["sha"]:return self.reply(409,"{}")
                if path and path.is_file():
                    mime={".pdf":"application/pdf",".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp",".md":"text/plain; charset=utf-8",".txt":"text/plain; charset=utf-8"}.get(path.suffix.lower())
                    return self.reply(200,path.read_bytes(),mime or "application/octet-stream","" if mime else path.name)
                return self.reply(404,"{}")
        except (OSError,KeyError,StopIteration,IndexError,ValueError):self.reply(404,"{}")
    def do_POST(self):
        if self.path!="/save" or not self.valid(True):return self.reply(403,"{}")
        try:
            n=int(self.headers.get("Content-Length",0))
            validate(0<n<48_000 and self.headers.get("Content-Type")=="application/json")
            fields=json.loads(self.rfile.read(n));validate(isinstance(fields,dict))
            result=self.server.book.update(fields)
            self.reply(200,as_json(result))
        except (ValueError,TypeError,KeyError,OSError) as exc:self.reply(400,as_json(dict(error=str(exc)[:240])))
def connect(book,port=0):
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    server.book=book
    server.token=secrets.token_urlsafe(27)
    server.touched=time.monotonic()
    return server
def run():
    ap=argparse.ArgumentParser()
    ap.add_argument("--scan",action="store_true")
    ap.add_argument("--no-browser",action="store_true")
    ap.add_argument("--port",type=int,default=0)
    args=ap.parse_args()
    book=Book()
    book.scan(force=True)
    print("RUBRIC ·",len(book.files),"локальных файлов.",book.model["focus"]["title"],flush=True)
    if args.scan:return
    server=connect(book,args.port)
    address="http://127.0.0.1:"+str(server.server_port)+"/"
    print(address,flush=True)
    if not args.no_browser:webbrowser.open(address)
    def watch():
        while time.monotonic()-server.touched<600:
            time.sleep(4)
            try:book.scan()
            except Exception as e:
                book.errors="Не удалось обновить реестр. Данные не заменены. "+str(e)[:140]
                print(book.errors,flush=True)
        server.shutdown()
    threading.Thread(target=watch,daemon=True).start()
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
if __name__=="__main__":run()
