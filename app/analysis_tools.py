"""Read-only ingestion and checks for RUBRIC. Never invoke macros or document links."""
import hashlib
import json
import logging
import math
import re
from pathlib import Path
from statistics import linear_regression
import zipfile

BASE=Path(__file__).resolve().parent
logging.getLogger("pypdf").setLevel(logging.ERROR)
def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()
def flat(text):
    return " ".join(text.replace("\x00"," ").split())
def norm(text):
    return flat(text.lower().replace("ё","е").replace("_"," "))
def documents(path):
    ext=path.suffix.lower()
    if path.stat().st_size>100_000_000:
        raise ValueError("Размер больше 100 МБ, нужна отдельная проверка")
    if ext in {".docx",".pptx",".xlsx"}:
        with zipfile.ZipFile(path) as a:
            if sum(x.file_size for x in a.infolist())>180_000_000:
                raise ValueError("Большой архив, нужна отдельная проверка")
    if ext==".pdf":
        from pypdf import PdfReader
        pdf=PdfReader(path)
        if pdf.is_encrypted and not pdf.decrypt(""):
            raise ValueError("PDF защищён паролем")
        if len(pdf.pages)>400:
            raise ValueError("PDF длиннее 400 страниц, нужна отдельная проверка")
        return [page.extract_text() or "" for page in pdf.pages]
    if ext==".docx":
        from docx import Document
        doc=Document(path)
        out=[]
        for block in doc.iter_inner_content():
            if hasattr(block,"rows"):
                out.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
            else:
                out.append(block.text)
        return ["\n".join(out)]
    if ext==".xlsx":
        import openpyxl
        book=openpyxl.load_workbook(path,read_only=True,data_only=True,keep_links=False)
        try:
            return [ws.title+"\n"+"\n".join(" | ".join(str(x) for x in row if x is not None)
                    for row in ws.iter_rows(max_row=min(ws.max_row or 3000,3000),
                        max_col=min(ws.max_column or 80,80),values_only=True)) for ws in book.worksheets]
        finally:
            book.close()
    if ext==".pptx":
        from lxml.etree import fromstring, XMLParser
        with zipfile.ZipFile(path) as a:
            names=[n for n in a.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml",n)]
            return [" ".join(x.text or "" for x in fromstring(a.read(n),parser=XMLParser(resolve_entities=False,no_network=True)).iter() if x.tag.endswith("}t"))
                    for n in sorted(names,key=lambda n:int(re.search(r"(\d+)\.xml",n)[1]))]
    if ext in {".txt",".md",".csv",".ics"}:
        data=path.read_bytes()[:4_000_000]
        try: return [data.decode("utf-8-sig")]
        except UnicodeDecodeError: return [data.decode("cp1251",errors="replace")]
    return []

PATTERNS={
    "M":r"\bмасу\b|моделировани[ея] автоматизированных систем управления|следящ[ае].{0,26}систем|типовых динамических звеньев",
    "I":r"\b(?:тпив|ппив|пив|esp32|micropico)\b|промышленного интернета вещей",
    "T":r"\bтса\b|технические средства автоматизации|терморезистивн|ипдрт|термопар",
    "E":r"электроавтоматик|\bэавуо\b|бесконтактные путевые",
    "A":r"\bадп\b|автоматизация дискретных производств",
    "P":r"проектная деятельность",
    "D":r"цифровые устройства и электроника|\bцуэ\b",
    "V":r"военная подготовка","F":r"физическая культура и спорт",
}
LAB=r"(?:\bл\.?\s*р\.?|лабораторн\w* работ\w*|\bотчет)\s*(?:№|n|#|-)?\s*(\d{1,2})(?!\d)"
def identify(name,pages,subjects,profile=None):
    title=norm(name+" "+(pages[0][:1800] if pages else ""))
    compact=norm("\n".join(pages))
    top=norm(pages[0][:2000] if pages else "")
    subj=[k for k,details in subjects.items() if k!="U" and (
        (k in PATTERNS and re.search(PATTERNS[k],title)) or
        any(norm(word) in title for word in [details.get("name",""),*details.get("keywords",[])] if norm(word))
    )]
    sub=subj[0] if len(subj)==1 else "U"
    lab=sorted(set(map(int,re.findall(LAB,title))))
    profile=profile or {}
    surname=norm(profile.get("surname",""))
    group_text=norm(profile.get("group",""))
    owner_pattern=re.compile(r"(?<!\w)"+re.escape(surname)+r"(?!\w)") if surname else None
    author=bool(owner_pattern and owner_pattern.search(top))
    def normalized_group(text):return re.sub(r"[\s–‑—-]+","",text)
    group=bool(group_text and normalized_group(group_text) in normalized_group(top))
    report=bool(re.search(r"выполнил|выполнила|выполнили|студент(?:ка)? группы",top))
    other=[]
    for i,pg in enumerate(pages):
        t=norm(pg[:1500])
        if re.search(r"выполнил|студент(?:ка)? группы",t) and owner_pattern and not owner_pattern.search(t) and re.search(r"отчет|лабораторн|проект",t):
            other.append(i+1)
    if "образец" in title or "пример оформления" in title or other:
        kind="Образец" if not author else "Разные авторы"
    elif re.search("методика рейтингового|распределение баллов",title): kind="Рейтинг"
    elif re.search("расписани|begin:vcalendar",title):kind="Расписание"
    elif re.search("методическ|требования к отчету|указания к выполнению",title):kind="Методичка"
    elif report and author:kind="Личный файл"
    elif re.search("вопросы к|вопросы по|билеты",title):kind="Вопросы"
    elif re.search("задани|варианты",title):kind="Задание"
    elif report:kind="Сверить автора"
    else:kind="Новый файл"
    remarks=[]
    if not compact or len(compact)<25:remarks.append("Нужен просмотр изображения или формата вручную.")
    if len(subj)>1:remarks.append("Несколько совпадений по дисциплинам.")
    if author:remarks.append("Фамилия из профиля есть в начале документа. Исходник защищён от правок. Приём не установлен.")
    if report and group_text and not group:remarks.append("Группа из профиля в начале документа не найдена.")
    if other:remarks.append("Обнаружены титулы без фамилии из профиля. Страницы "+", ".join(map(str,other[:10]))+".")
    if lab:remarks.append("Номера в заголовке или имени файла — "+", ".join(map(str,lab))+".")
    if kind=="Личный файл" and lab:
        missing=[s for s,p in [("цель",r"цел[ьи]"),("вывод",r"вывод|заключение")] if not re.search(p,compact)]
        if missing:remarks.append("Проверить по тексту и изображениям — "+", ".join(missing)+".")
    if kind in {"Рейтинг","Методичка","Задание","Расписание"}:
        nums=sorted(set(map(int,re.findall(LAB,compact))))
        if nums:remarks.append("В тексте встречаются номера "+", ".join(map(str,nums[:24]))+". Это не перечень долгов.")
    snippets=[]
    for i,page in enumerate(pages):
        for m in re.finditer(r"требования к отч[её]ту|содержание отч[её]та|срок сдачи|сдать до|допуск к|загру[зж]|экзамен|преподаватель|проверил|^DTSTART",page,re.I|re.M):
            snippets.append(("с. "+str(i+1)+" · " if len(pages)>1 else "")+flat(page[m.start():m.start()+184]))
            if len(snippets)>=4:break
        if len(snippets)>=4:break
    return dict(sub=sub,kind=kind,note=" ".join(remarks) or "Требуется сверка назначения.",nums=lab,
                hints=snippets,preview=flat(pages[0])[:240] if pages else "",units=len(pages),
                candidate=kind=="Личный файл" and group and sub!="U" and len(lab)==1)
def analyze(path,subjects,profile=None):
    try:return identify(path.name,documents(path),subjects,profile)
    except Exception as e:
        msg=str(e) if isinstance(e,ValueError) else type(e).__name__
        return dict(sub="U",kind="Проверить",note="Не удалось извлечь текст. "+msg[:120])
def checks(path=None):
    # Reading only the verified input tables. Rechecks are invalidated on source changes.
    path=path or BASE/"checks.json"
    if not path.is_file():return {}
    d=json.loads(path.read_text(encoding="utf-8-sig"))
    eq=lambda a,b,tol=0.0050001:abs(a-b)<=tol
    n=0
    size,extra=divmod(len(d["t5"]),3)
    if extra or not size:raise ValueError("Для сверки нужны три таблицы одинаковой длины")
    for a,b,c in zip(d["t5"][:size],d["t5"][size:2*size],d["t5"][2*size:]):
        v=a[1:4]; avg=sum(v)/3; diff=[x-avg for x in v]; limits=[.3+.005*x for x in v[:2]]
        expected=[avg]+diff+[100*x/avg for x in diff]+limits+[100*lim/x for lim,x in zip(limits,v)]+[1.8,180/v[-1]]
        actual=a[4:]+b[3:]+c[2:]
        if len(expected)==len(actual) and all(eq(x,y,.00005001 if i in (7,8) else .0050001)
            for i,(x,y) in enumerate(zip(expected,actual))) and a[1:3]==b[1:3] and v[2]==c[1]:n+=1
    def series(seq,ambient):
        x0=seq[0][0]; ratios=[(x-ambient)/(x0-ambient) for x,_,_ in seq]
        y=[math.log(abs(r)) for r in ratios]
        slope=linear_regression([t for _,t,_ in seq],y).slope
        return abs(1/slope),sum(r<=0 for r in ratios),sum(eq(x,row[2],.00050001) for x,row in zip(y,seq))
    air,_,na=series(d["air"],d["ambient_air"])
    water,undefined,nw=series(d["water"],d["ambient_water"])
    count=sum(int(r[-1]) for r in d["gps"])
    N=sum(int(r[-1])*(len(r)-2) for r in d["gps"])
    Q=sum(int(r[-1])*sum(r[1:-1]) for r in d["gps"])
    m=math.ceil(Q/(22*60*.9));util=Q/(m*22*60*.9)
    h=math.floor(4/(1.1*.6)-1)
    capacity=h*math.ceil(N*math.sqrt(1-.5)/h)
    pct=f"{util*100:.1f}".replace(".",",")
    air_text=f"{air:.2f}".replace(".",",")
    water_text=f"{water:.2f}".replace(".",",")
    return {
        "gps":f"ГПС. {count} деталей, {N} деталеопераций, {Q:.0f} мин и {m} ГПМ. Загрузка {pct} %, расчётная вместимость {capacity} ячеек.",
        "t5":f"Совпало {n} из {size} строк по трём таблицам. Сверены средние, отклонения и допуски. Сравнение со средним не подтверждает класс точности.",
        "t6":f"Воздух — {na}/{len(d['air'])} значений, постоянная времени {air_text} с. Вода — {undefined} из {len(d['water'])} отношений неположительны. Для логарифма модуля совпало {nw}/{len(d['water'])} значений, обратный наклон {water_text} с."
    }
