"""Discovery and metadata catalogue. No downloads or automatic collection expansion."""
import hashlib
import http.client
import json
import re
import random
from email.utils import parsedate_to_datetime
import sqlite3
import time
import urllib.parse
from pathlib import Path
from html.parser import HTMLParser

PROVIDERS = {
    "Google Drive": ["drive.google.com"],
    "Google Fotos": ["photos.google.com", "photos.app.goo.gl"],
    "MEGA": ["mega.nz", "mega.co.nz"],
    "MediaFire": ["mediafire.com"],
    "Dropbox": ["dropbox.com", "www.dropbox.com"],
    "OneDrive": ["onedrive.live.com", "1drv.ms"],
    "4shared": ["4shared.com", "www.4shared.com"],
    "GoFile": ["gofile.io"],
    "Pixeldrain": ["pixeldrain.com"],
    "pCloud": ["pcloud.com"],
    "Box": ["box.com"],
    "Yandex Disk": ["disk.yandex.com"],
    "Proton Drive": ["drive.proton.me"],
}
# The host allowlist is exact, not suffix-based. Aliases are allowed for validation.
SEARCH_DOMAINS = [h for hs in PROVIDERS.values() for h in hs if not h.startswith("www.")]
HOSTS = {h: p for p, hs in PROVIDERS.items() for h in hs}
# Additional exact sharing hosts; do not expand the configured search domains.
HOSTS.update({"my.pcloud.com":"pCloud","e.pcloud.link":"pCloud","u.pcloud.link":"pCloud","disk.yandex.ru":"Yandex Disk","yadi.sk":"Yandex Disk"})
HOSTS["app.box.com"]="Box"
PREVIEW_HOSTS={**HOSTS,"lh3.googleusercontent.com":"Google Drive"}
SEARCH_PREFIXES = {
    "drive.google.com": ("drive.google.com/file/d/",),
    "photos.google.com": ("photos.google.com/share/", "photos.google.com/photo/"),
    "photos.app.goo.gl": ("photos.app.goo.gl",),
    "mega.nz": ("mega.nz/file/",),
    "mega.co.nz": ("mega.co.nz/file/",),
    "mediafire.com": ("mediafire.com/file/",),
    "dropbox.com": ("www.dropbox.com/s/", "www.dropbox.com/scl/fi/"),
    "onedrive.live.com": ("onedrive.live.com",),
    "1drv.ms": ("1drv.ms",),
    "4shared.com": ("www.4shared.com/photo/", "www.4shared.com/video/", "www.4shared.com/file/"),
    "gofile.io": ("gofile.io/d/",),
    "pixeldrain.com": ("pixeldrain.com/u/",),
    "pcloud.com": ("my.pcloud.com/publink/show", "e.pcloud.link/publink/show", "u.pcloud.link/publink/show"),
    "box.com": ("app.box.com/s/",),
    "disk.yandex.com": ("disk.yandex.com/d/", "disk.yandex.com/i/"),
    "drive.proton.me": ("drive.proton.me/urls/",),
}
DEFAULTS = {
    "interval_min": 30, "interval_max": 40, "timeout": 35, "pages": 15, "batch_pages": 5, "empty_pages": 2,
    "language": "all", "time_range": "month", "guard_port": 8890,
    "domains": SEARCH_DOMAINS.copy(), "terms": "", "search_prefixes": {k:list(v) for k,v in SEARCH_PREFIXES.items()},
    "auto_search": True, "auto_hours":6, "search_profiles":["image","video"], "profile_pages":3,
    "validation_timeout": 20, "recheck_days": 7, "retry_hours": 24, "validation_block_hours":24, "validation_rate_hours":1,
}
IMAGE_EXT = r"\.(?:jpg|jpeg|png|webp|gif|avif|bmp|tiff?|heic|heif|svg|dng|cr2|cr3|nef|arw|raf|orf|rw2|apng|jxl)(?=$|[\s?#)\]])"
NON_MEDIA_EXT = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv|tsv|epub|mobi|zip|rar|7z|tar|gz|bz2|xz|exe|msi|apk|iso|dmg|deb|rpm|mp3|wav|flac|aac|m4a|opus)$",re.I)
NON_MEDIA_TYPES={"application/pdf","application/msword","application/vnd.ms-excel","application/vnd.ms-powerpoint","application/rtf","text/rtf","text/csv","text/tab-separated-values","application/zip","application/x-zip-compressed","application/x-rar-compressed","application/vnd.rar","application/x-7z-compressed","application/x-tar","application/gzip","application/x-msdownload","application/vnd.android.package-archive","application/epub+zip"}
VIDEO_EXT = r"\.(?:mp4|m4v|webm|mov|mkv|avi|mpeg|mpg|wmv|flv|3gp|3g2|ogv|mts|m2ts|vob|ts)(?=$|[\s?#)\]])"
# Positive publication/rights signals. A search-index entry alone is not consent.
PUBLIC_SIGNAL = re.compile(r"\b(?:creative commons|cc[- ]by(?:[- ]sa)?|cc0|public domain|dom[ií]nio p[uú]blico|dominio publico|openly licensed|open access|official public|published for public|public gallery|galeria p[uú]blica|galer[ií]a p[uú]blica|public photo (?:album|collection)|public video collection|free to reuse|licensed media)\b", re.I)
MEDIA_WORDS = re.compile(r"\b(?:photo(?:s|graphy|graphs)?|image[s]?|foto[s]?|imagen(?:es)?|image[ns]?|imagens|picture[s]?|video[s]?|v[ií]deo[s]?|gallery|galeria)\b", re.I)
BLOCK_SIGNAL = re.compile(r"\b(?:private|confidential|leaked|nonconsensual|revenge porn|privad[oa]s?|confidencial|vazad[oa]s?|leak[s]?)\b", re.I)

# Supplemental queries retain independent pagination and never replace the broad query.
SEARCH_PROFILES={"image":'("jpg" OR "jpeg" OR "png" OR "webp" OR "gif" OR "heic")',
                 "video":'("mp4" OR "mov" OR "webm" OR "mkv" OR "avi")'}
CATEGORIES={"photo":"Fotografia","screenshot":"Captura de tela","illustration":"Ilustração","animation":"Animação",
            "image":"Imagem","video":"Vídeo","recording":"Gravação","clip":"Clipe","folder":"Pasta",
            "document":"Documento (indício)","audio":"Áudio (indício)","archive":"Arquivo compactado (indício)",
            "software":"Software (indício)","unknown":"Não identificado"}

def split_target(target):
    prefix,_,profile=target.partition("|")
    return prefix,profile

def search_targets(cfg):
    prefixes=list(dict.fromkeys(p for d in cfg["domains"] for p in cfg["search_prefixes"][d]))
    return prefixes+[p+"|"+profile for profile in cfg.get("search_profiles",[]) for p in prefixes]

def classification(title,url="",snippet="",name="",mime="",kind=None):
    """Heuristics, not proof of availability or ownership. Prefer MIME and actual filename."""
    mime=(mime or "").lower().split(";",1)[0]
    path=urllib.parse.unquote(urllib.parse.urlsplit(url).path)
    def hint(value):
        for pattern,typ in ((IMAGE_EXT,"image"),(VIDEO_EXT,"video")):
            m=re.search(pattern,value,re.I)
            if m: return typ,m.group(0).lstrip(".").lower()
        m=re.search(r"\.(pdf|docx?|xlsx?|pptx?|odt|txt|csv|epub|mp3|wav|flac|aac|m4a|opus|zip|rar|7z|tar|gz|exe|msi|apk|iso|dmg|deb|rpm)(?=$|[\s?#)\]])",value,re.I)
        if m:
            ext=m.group(1).lower()
            group="audio" if ext in ("mp3","wav","flac","aac","m4a","opus") else "archive" if ext in ("zip","rar","7z","tar","gz") else "software" if ext in ("exe","msi","apk","iso","dmg","deb","rpm") else "document"
            return group,ext
        return None,""
    actual_kind="image" if mime.startswith("image/") else "video" if mime.startswith("video/") else "folder" if kind=="folder" else None
    detected,fmt,source=None,"",""
    for value,label in ((name,"Nome do provedor"),(path,"Extensão da URL"),(title,"Título"),(snippet,"Descrição da busca")):
        result,ext=hint(value)
        if result and (not actual_kind or result==actual_kind):
            detected,fmt,source=result,ext,label
            break
    if actual_kind:
        detected=actual_kind
        if mime.startswith(("image/","video/")):
            fmt=mime.split("/",1)[1].replace("x-","").replace("+xml","")
            source="MIME"
        else: source="Metadados do provedor"
    elif kind in ("image","video"):
        if detected!=kind: fmt,source="","Tipo informado"
        detected=kind
        source=source or "Tipo informado"
    label_text=(name+" "+title).replace("_"," ")
    if not detected:
        for typ,pattern in (("video",r"\b(?:videos?|v[ií]deos?|recording|grava[cç][aã]o|screencast|timelapse|trailer|clip)\b"),
                            ("image",r"\b(?:photos?|photography|fotos?|fotografias?|screenshots?|capturas? de tela|ilustra[cç][aã]o|illustration|images?|imagens?|picture[s]?)\b")):
            if re.search(pattern,label_text,re.I): detected,source=typ,"Título/nome";break
        if not detected and MEDIA_WORDS.search(snippet):
            detected="video" if re.search(r"\b(?:videos?|v[ií]deos?)\b",snippet,re.I) else "image"
            source="Descrição da busca"
    category=detected or "unknown"
    if detected=="image":
        if re.search(r"\b(?:screenshots?|screen[ _-]?capture|captura[s]? de tela|print[ _-]?screen)\b",label_text,re.I): category="screenshot"
        elif fmt in ("gif","apng") or re.search(r"\b(?:animation|anima[cç][aã]o|animated|animado)\b",label_text,re.I): category="animation"
        elif fmt=="svg" or re.search(r"\b(?:illustration|ilustra[cç][aã]o|vector|vetor|wallpaper|artwork|desenho)\b",label_text,re.I): category="illustration"
        elif re.search(r"\b(?:photo[s]?|photography|foto[s]?|fotografia[s]?)\b|(?:^|[ _-])(?:IMG|DSC|DSCF|PXL)[ _-]?\d",label_text,re.I) or fmt in ("dng","cr2","cr3","nef","arw","raf","orf","rw2"): category="photo"
    elif detected=="video":
        if re.search(r"\b(?:recording|grava[cç][aã]o|screencast|screen[ _-]?record|timelapse)\b",label_text,re.I): category="recording"
        elif re.search(r"\b(?:clip[s]?|clipe[s]?|trailer[s]?)\b",label_text,re.I): category="clip"
        elif re.search(r"\b(?:animation|anima[cç][aã]o|animated)\b",label_text,re.I): category="animation"
    return {"kind":detected if detected in ("image","video","folder") else "unknown","category":category,"file_format":fmt,"classification_source":source or "Sem indícios"}

def update_classification(db,mid,confirmed_kind=None):
    row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
    if not row: return
    # Only use confirmed type from provider or manually informed type, not old guesses.
    kind=confirmed_kind or (row["kind"] if row["source"]=="manual" or row["manual_verified_at"] is not None or row["metadata_mime"].startswith(("image/","video/")) or row["kind"]=="folder" else None)
    result=classification(row["title"],row["url"],name=row["metadata_name"],mime=row["metadata_mime"],kind=kind)
    if result["kind"]=="unknown" and row["kind"] in ("image","video","folder") and result["category"]=="unknown":
        return
    db.execute("UPDATE media SET kind=?,category=?,file_format=?,classification_source=? WHERE id=?",
               (result["kind"],result["category"],result["file_format"],result["classification_source"],mid))

def db_open(path):
    db=sqlite3.connect(path,timeout=10)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA foreign_keys=ON")
    return db

def initialize(path):
    with db_open(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        first_durable_search=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='search_runs'").fetchone() is None
        db.executescript("""
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS checkpoints(domain TEXT PRIMARY KEY,page INTEGER NOT NULL DEFAULT 1,empty INTEGER NOT NULL DEFAULT 0,checked REAL,done INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS seen(domain TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(domain,digest));
        CREATE TABLE IF NOT EXISTS non_media(digest TEXT PRIMARY KEY,provider TEXT NOT NULL,reason TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS validation_blocks(provider TEXT PRIMARY KEY,until REAL NOT NULL,reason TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY,url TEXT NOT NULL UNIQUE,domain TEXT NOT NULL,provider TEXT NOT NULL,title TEXT NOT NULL,kind TEXT NOT NULL,source TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,checked REAL,detail TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS media_validation_idx ON media(state,checked,provider);
        CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY,ts REAL NOT NULL,kind TEXT NOT NULL,message TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS search_runs(id INTEGER PRIMARY KEY, phase TEXT NOT NULL, config TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS search_targets(run_id INTEGER NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE, domain TEXT NOT NULL, seq INTEGER NOT NULL, next_page INTEGER NOT NULL, collected INTEGER NOT NULL DEFAULT 0, empty INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,domain));
        CREATE TABLE IF NOT EXISTS search_engine_stats(run_id INTEGER NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE, engine TEXT NOT NULL, hits INTEGER NOT NULL DEFAULT 0, relevant INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0, warnings INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,engine));
        CREATE TABLE IF NOT EXISTS search_pages(run_id INTEGER NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE, domain TEXT NOT NULL, page INTEGER NOT NULL, received REAL NOT NULL, payload TEXT, result_count INTEGER NOT NULL, warnings INTEGER NOT NULL, fingerprint TEXT NOT NULL DEFAULT '', processed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,domain,page));
        """)
        target_columns={r["name"] for r in db.execute("PRAGMA table_info(search_targets)")}
        for column,definition in (("retry_at","REAL NOT NULL DEFAULT 0"),("failures","INTEGER NOT NULL DEFAULT 0"),("last_error","TEXT NOT NULL DEFAULT ''"),("deferred","INTEGER NOT NULL DEFAULT 0"),("stats_json","TEXT NOT NULL DEFAULT '{}'")):
            if column not in target_columns: db.execute(f"ALTER TABLE search_targets ADD COLUMN {column} {definition}")
        if "resume_next" not in {r["name"] for r in db.execute("PRAGMA table_info(checkpoints)")}:
            db.execute("ALTER TABLE checkpoints ADD COLUMN resume_next INTEGER NOT NULL DEFAULT 0")
        if "thumbnail_url" not in {r["name"] for r in db.execute("PRAGMA table_info(media)")}:
            db.execute("ALTER TABLE media ADD COLUMN thumbnail_url TEXT NOT NULL DEFAULT ''")
        media_columns={r["name"] for r in db.execute("PRAGMA table_info(media)")}
        for column,definition in (("access_authorized","INTEGER NOT NULL DEFAULT 0"),("verification_result","TEXT NOT NULL DEFAULT ''"),("metadata_source","TEXT NOT NULL DEFAULT ''"),("metadata_name","TEXT NOT NULL DEFAULT ''"),("metadata_mime","TEXT NOT NULL DEFAULT ''"),("metadata_size","INTEGER"),("category","TEXT NOT NULL DEFAULT 'unknown'"),("file_format","TEXT NOT NULL DEFAULT ''"),("classification_source","TEXT NOT NULL DEFAULT ''"),("manual_verified_at","REAL")):
            if column not in media_columns: db.execute(f"ALTER TABLE media ADD COLUMN {column} {definition}")
        if "stats_json" not in {r["name"] for r in db.execute("PRAGMA table_info(search_runs)")}:
            db.execute("ALTER TABLE search_runs ADD COLUMN stats_json TEXT NOT NULL DEFAULT '{}'")
        # Requeue older unavailable entries for confirmation, rather than permanently retaining them.
        db.execute("DELETE FROM media WHERE state IN ('unavailable','candidate_unavailable') AND detail='HTTP 410'")
        db.execute("UPDATE media SET state=CASE WHEN state='candidate_unavailable' THEN 'awaiting' ELSE 'pending' END,verification_result='missing' WHERE state IN ('unavailable','candidate_unavailable') AND detail='HTTP 404'")
        db.execute("UPDATE media SET state=CASE WHEN state='candidate_unavailable' THEN 'awaiting' ELSE 'pending' END WHERE state IN ('unavailable','candidate_unavailable')")
        # Move legacy unverified discoveries into the pre-review queue; preserve approved items.
        db.execute("UPDATE media SET state='awaiting' WHERE source='search' AND state='review' AND checked IS NULL")
        if "warnings_json" not in {r["name"] for r in db.execute("PRAGMA table_info(activity)")}:
            db.execute("ALTER TABLE activity ADD COLUMN warnings_json TEXT NOT NULL DEFAULT '[]'")
        if first_durable_search:
            db.execute("UPDATE settings SET value='0' WHERE key='pages' AND value='10'")
        for k,v in DEFAULTS.items():
            db.execute("INSERT OR IGNORE INTO settings VALUES(?,?)",(k,json.dumps(v,ensure_ascii=False)))
        db.execute("INSERT OR IGNORE INTO settings VALUES('next_auto_at',?)",(json.dumps(time.time()+DEFAULTS["auto_hours"]*3600),))
        if not db.execute("SELECT 1 FROM settings WHERE key='six_hour_cycle_v1'").fetchone():
            # Explicitly activate the requested cycle on existing installs once.
            for key,value in (("auto_search",True),("auto_hours",6),("next_auto_at",time.time())):
                db.execute("UPDATE settings SET value=? WHERE key=?",(json.dumps(value),key))
            db.execute("INSERT INTO settings VALUES('six_hour_cycle_v1','true')")
            log(db,"system","Agendamento ativado: busca e verificação a cada 6 horas; primeira execução disponível imediatamente.")
        if not db.execute("SELECT 1 FROM settings WHERE key='classification_v1'").fetchone():
            for item in db.execute("SELECT id FROM media WHERE state!='nonmedia'").fetchall(): update_classification(db,item["id"])
            db.execute("INSERT INTO settings VALUES('classification_v1','true')")
        if not db.execute("SELECT 1 FROM settings WHERE key='approval_gate_v1'").fetchone():
            # Preserve all records and prior authorization; unconfirmed catalogue items return to review/queue.
            moved=db.execute("""UPDATE media SET state=CASE WHEN checked IS NULL OR verification_result IN ('','missing') THEN 'awaiting' ELSE 'review' END,
                access_authorized=1
                WHERE state IN ('approved','available','pending') AND manual_verified_at IS NULL
                AND NOT (verification_result='available' AND kind IN ('image','video') AND checked IS NOT NULL)""").rowcount
            db.execute("INSERT INTO settings VALUES('approval_gate_v1','true')")
            if moved: log(db,"system",f"{moved} mídias sem confirmação anterior retornaram à revisão ou verificação; nenhum link foi apagado.")
        db.execute("CREATE INDEX IF NOT EXISTS media_category_idx ON media(state,category)")
        db.execute("INSERT OR IGNORE INTO settings VALUES('cursor','0')")
        db.execute("INSERT OR IGNORE INTO settings VALUES('last_search','0')")
        previous=get_settings(db)
        # Keep a possible in-flight cooldown from the earlier fixed-interval version.
        legacy_delay=previous.get("interval",0)
        legacy_deadline=previous.get("last_search",0)+legacy_delay if previous.get("last_search") else 0
        db.execute("INSERT OR IGNORE INTO settings VALUES('next_search_at',?)",(json.dumps(legacy_deadline),))
        db.execute("INSERT OR IGNORE INTO settings VALUES('search_delay',?)",(json.dumps(legacy_delay),))
        db.execute("DELETE FROM settings WHERE key='interval'")
        # One-time migration: old URL hashes marked generic cannot be individually reclassified.
        # Keep all actual nonmedia exclusions, authorized catalogue entries and unprocessed pages.
        if not db.execute("SELECT 1 FROM settings WHERE key='prefix_strategy_v1'").fetchone():
            legacy=db.execute("SELECT 1 FROM search_runs LIMIT 1").fetchone()
            cleared=db.execute("DELETE FROM non_media WHERE reason='Página genérica do provedor, não é um link de mídia.'").rowcount
            db.execute("UPDATE media SET state='triage',detail='Formato reavaliado; autorização pendente.' WHERE state='nonmedia' AND detail IN ('Página genérica do provedor, não é um link de mídia.','Lista negra: Página genérica do provedor, não é um link de mídia.')")
            db.execute("UPDATE search_runs SET phase=CASE WHEN EXISTS (SELECT 1 FROM search_pages p WHERE p.run_id=search_runs.id AND p.processed=0) THEN 'processing' ELSE 'complete' END,updated=? WHERE phase!='complete'",(time.time(),))
            db.execute("DELETE FROM checkpoints")
            db.execute("UPDATE settings SET value='0' WHERE key='cursor'")
            db.execute("UPDATE settings SET value=? WHERE key='terms'",(json.dumps(""),))
            db.execute("INSERT INTO settings VALUES('prefix_strategy_v1','true')")
            if legacy or cleared:
                log(db,"system",f"Busca por prefixos ativada. {cleared} exclusões genéricas antigas reavaliáveis; páginas pendentes preservadas. A próxima rodada nova começa do início.")
        # One-time application of the requested rotation and recent-results window.
        # Do not mix old unrestricted pages with the new 30-day queries.
        if not db.execute("SELECT 1 FROM settings WHERE key='rotation_strategy_v1'").fetchone():
            legacy_run=db.execute("SELECT 1 FROM search_runs LIMIT 1").fetchone()
            for key in ("pages","batch_pages","time_range"):
                db.execute("UPDATE settings SET value=? WHERE key=?",(json.dumps(DEFAULTS[key]),key))
            db.execute("UPDATE search_runs SET phase=CASE WHEN EXISTS (SELECT 1 FROM search_pages p WHERE p.run_id=search_runs.id AND p.processed=0) THEN 'processing' ELSE 'complete' END,updated=? WHERE phase!='complete'",(time.time(),))
            db.execute("DELETE FROM checkpoints")
            db.execute("UPDATE settings SET value='0' WHERE key='cursor'")
            db.execute("INSERT INTO settings VALUES('rotation_strategy_v1','true')")
            if legacy_run:
                log(db,"system","Rotação ativada: 5 páginas consecutivas, máximo de 15 por consulta e janela de 30 dias. Histórico e páginas pendentes preservados.")


def get_settings(db):
    return {r["key"]:json.loads(r["value"]) for r in db.execute("SELECT key,value FROM settings")}

def save_settings(db, incoming):
    out={}
    bounds={"auto_hours":(1,168),"profile_pages":(1,15),"interval_min":(15,3600),"interval_max":(15,3600),"timeout":(5,35),"pages":(0,25),"batch_pages":(1,25),"empty_pages":(1,5),"guard_port":(1024,65535),"validation_timeout":(5,30),"recheck_days":(1,365),"retry_hours":(1,168),"validation_block_hours":(1,168),"validation_rate_hours":(1,168)}
    previous=get_settings(db)
    for k,(lo,hi) in bounds.items():
        v=incoming.get(k,previous.get(k,DEFAULTS[k]))
        if type(v) is not int or not lo<=v<=hi: raise ValueError(f"{k}: informe {lo}–{hi}")
        out[k]=v
    if out["interval_min"]>out["interval_max"]: raise ValueError("O intervalo mínimo não pode superar o máximo.")
    lang=incoming.get("language","all")
    if not isinstance(lang,str) or not re.fullmatch(r"(?:all|[a-z]{2,3}(?:-[A-Za-z]{2,4})?)",lang): raise ValueError("Idioma inválido")
    out["language"]=lang
    tr=incoming.get("time_range",DEFAULTS["time_range"])
    if tr not in ("","day","week","month","year"): raise ValueError("Janela temporal inválida")
    out["time_range"]=tr
    domains=incoming.get("domains",SEARCH_DOMAINS)
    if not isinstance(domains,list) or any(not isinstance(h,str) or h not in SEARCH_DOMAINS for h in domains): raise ValueError("Domínio não autorizado")
    out["domains"]=list(dict.fromkeys(domains))
    if not out["domains"]: raise ValueError("Selecione pelo menos um domínio")
    terms=incoming.get("terms","")
    if not isinstance(terms,str) or len(terms)>150 or any(part.startswith(("!",":","site:")) for part in terms.split()): raise ValueError("Termos complementares inválidos")
    out["terms"]=terms.strip()
    prefix_input=incoming.get("search_prefixes",get_settings(db).get("search_prefixes",DEFAULTS["search_prefixes"]))
    if not isinstance(prefix_input,dict) or any(k not in SEARCH_DOMAINS for k in prefix_input): raise ValueError("Consultas inválidas")
    prefixes={}
    for domain in SEARCH_DOMAINS:
        values=prefix_input.get(domain,DEFAULTS["search_prefixes"][domain])
        if not isinstance(values,list) or not 1<=len(values)<=12: raise ValueError(f"{domain}: informe de 1 a 12 consultas")
        parsed=[]
        for value in values:
            if not isinstance(value,str) or len(value)>180: raise ValueError(f"{domain}: prefixo inválido")
            value=value.strip().removeprefix("site:").removeprefix("https://")
            if not re.fullmatch(r"[a-z0-9.-]+(?:/[A-Za-z0-9_./-]*)?",value) or "//" in value or any(p in (".","..") for p in value.split("/")):
                raise ValueError(f"{domain}: use apenas host e caminho público, sem parâmetros")
            host=value.split("/",1)[0]
            if HOSTS.get(host)!=HOSTS[domain]: raise ValueError(f"{domain}: use um host do mesmo provedor")
            if value not in parsed: parsed.append(value)
        prefixes[domain]=parsed
    out["search_prefixes"]=prefixes
    auto=incoming.get("auto_search",previous.get("auto_search",True))
    if type(auto) is not bool: raise ValueError("Agendamento inválido")
    profiles=incoming.get("search_profiles",previous.get("search_profiles",[]))
    if not isinstance(profiles,list) or any(not isinstance(p,str) or p not in SEARCH_PROFILES for p in profiles): raise ValueError("Perfis inválidos")
    out["auto_search"]=auto
    out["search_profiles"]=list(dict.fromkeys(profiles))
    if auto!=previous.get("auto_search") or out["auto_hours"]!=previous.get("auto_hours"):
        db.execute("UPDATE settings SET value=? WHERE key='next_auto_at'",(json.dumps(time.time()+out["auto_hours"]*3600),))
    for k,v in out.items():
        db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,json.dumps(v,ensure_ascii=False)))
    return out

def normalize_url(value):
    if not isinstance(value,str) or not 1<=len(value)<=2048 or any(ord(c)<32 for c in value): return None
    try:
        u=urllib.parse.urlsplit(value)
        host=u.hostname
        if u.scheme!="https" or not host or host not in HOSTS or u.username or u.password or u.port not in (None,443): return None
        if host in ("mega.nz","mega.co.nz"):
            # Require complete, already supplied links. Never infer or search for keys.
            if not (re.fullmatch(r"/(?:file|folder)/[A-Za-z0-9_-]+/?",u.path) and re.fullmatch(r"[A-Za-z0-9_-]{16,100}",u.fragment or "")):
                return None
        if u.path in ("","/") and not u.query: return None
        return urllib.parse.urlunsplit(("https",host,u.path or "/",u.query,u.fragment if host in ("mega.nz","mega.co.nz","drive.proton.me") else ""))
    except ValueError: return None

def normalize_thumbnail(value, media_url):
    """Only supplied HTTPS preview links on the same supported provider."""
    if not isinstance(value,str) or not value or len(value)>2048 or any(ord(c)<32 for c in value): return ""
    try:
        u=urllib.parse.urlsplit(value)
        media=urllib.parse.urlsplit(media_url)
        if (u.scheme!="https" or u.hostname not in PREVIEW_HOSTS or PREVIEW_HOSTS[u.hostname]!=HOSTS.get(media.hostname)
                or u.username or u.password or u.port not in (None,443) or not u.path or u.path=="/"):
            return ""
        return urllib.parse.urlunsplit(("https",u.hostname,u.path,u.query,""))
    except ValueError: return ""

def media_access_allowed(row):
    return row["state"] in ("approved","available","pending") or (row["state"]=="review" and bool(row["access_authorized"]))

def direct_media_candidate(row):
    """Do not confuse metadata about a file with a direct link to its bytes."""
    url=row["url"];u=urllib.parse.urlsplit(url)
    mime=row["metadata_mime"]
    source=row["metadata_source"]
    if "HTTP HEAD" in source and mime.startswith(("image/","video/")):
        return True
    if "(HTML)" in source or "Página HTML acessível" in row["detail"]:
        return False
    provider=HOSTS.get(u.hostname)
    share_prefixes={
        "Google Drive":("/file/d/","/drive/","/open"),
        "Google Fotos":("/share/","/photo/"),
        "MEGA":("/file/","/folder/"),
        "Dropbox":("/s/","/scl/fi/"),
        "MediaFire":("/file/",),
        "OneDrive":("/",),
        "4shared":("/photo/","/video/","/file/"),
        "GoFile":("/d/",),
        "Pixeldrain":("/u/","/l/"),
        "pCloud":("/publink/",),
        "Box":("/s/",),
        "Yandex Disk":("/d/","/i/"),
        "Proton Drive":("/urls/",),
    }
    return not any(u.path.startswith(prefix) for prefix in share_prefixes.get(provider,()))

def preview_url(row):
    """Return a link without retrieving bytes; only after individual authorization."""
    if not media_access_allowed(row) or row["kind"] not in ("image","video"): return ""
    url=row["url"]
    thumb=normalize_thumbnail(row["thumbnail_url"],url)
    if thumb and (thumb!=url or direct_media_candidate(row)): return thumb
    if direct_media_candidate(row) and row["kind"]=="image" and (re.search(IMAGE_EXT,urllib.parse.urlsplit(url).path,re.I)
                                  or ((row["state"]=="available" or row["verification_result"]=="available") and (row["detail"].startswith("image/") or row["metadata_mime"].startswith("image/")))):
        return normalize_thumbnail(url,url)
    return ""

STREAM_IMAGE_TYPES={"image/jpeg","image/png","image/webp","image/gif","image/avif","image/bmp","image/tiff","image/heic","image/heif"}
STREAM_VIDEO_TYPES={"video/mp4","video/webm","video/quicktime","video/mpeg","video/x-matroska","video/x-msvideo","video/ogg","video/3gpp"}
MAX_STREAM_BYTES=128*1024*1024

def stream_target(row,mode):
    if not media_access_allowed(row): return ""
    if mode=="preview": return preview_url(row)
    if mode!="source" or row["kind"] not in ("image","video") or not direct_media_candidate(row): return ""
    mime=row["metadata_mime"]
    if mime in (STREAM_IMAGE_TYPES|STREAM_VIDEO_TYPES) or re.search(IMAGE_EXT if row["kind"]=="image" else VIDEO_EXT,urllib.parse.urlsplit(row["url"]).path,re.I):
        return normalize_url(row["url"]) or ""
    return ""

def authorize_review_access(db,mid,authorized=False):
    if authorized is not True: raise ValueError("Confirme que possui autorização para visualizar esta mídia.")
    return db.execute("UPDATE media SET access_authorized=1 WHERE id=? AND state='review'",(mid,)).rowcount

def search_domain_match(domain,host):
    domain=domain.split("/",1)[0]
    return host==domain or (host in HOSTS and domain in HOSTS and HOSTS[host]==HOSTS[domain] and host.removeprefix("www.")==domain.removeprefix("www."))

def classify(title,url):
    kind=classification(title,url)["kind"]
    return kind if kind!="unknown" else None

def generic_provider_url(url):
    """Ignore service navigation, not an unknown but potentially valid share link."""
    u=urllib.parse.urlsplit(url)
    path=urllib.parse.unquote(u.path).strip("/")
    parts=path.lower().split("/")
    section=parts[0] if parts else ""
    query=urllib.parse.parse_qs(u.query)
    provider=HOSTS.get(u.hostname)
    if provider=="Google Drive":
        if re.fullmatch(r"drive/(?:u/[0-9]+/)?(?:my-drive|shared-with-me|recent|starred|trash|computers|search|priority|home|storage)",path.lower()): return True
        if path.lower() in ("drive","file","file/d","drive/folders") or re.fullmatch(r"drive/u/[0-9]+(?:/folders)?",path.lower()): return True
        if u.path in ("/open","/uc") and not query.get("id"): return True
    if u.hostname=="photos.google.com" and path.lower() in ("photos","albums","sharing","share","photo","album","explore","collections","favorites","trash"): return True
    if provider=="Pixeldrain" and path.lower() in ("u","l","d","api/file"): return True
    if provider=="Yandex Disk" and section in ("client","disk","settings","auth"): return True
    if provider=="pCloud" and path.lower()=="publink/show":
        return not bool(query.get("code"))
    if not path:
        # OneDrive sharing links can encode the item in the query on the root path.
        return not (provider=="OneDrive" and any(query.get(k) for k in ("id","resid","authkey")))
    generic={"about","about-us","account","accounts","auth","blog","careers","contact","contact-us","cookies","developer","developers","docs","documentation","faq","features","help","help-center","home","legal","login","log-in","logout","pricing","privacy","privacy-policy","register","search","security","settings","signin","sign-in","signup","sign-up","status","support","terms","terms-of-service","tos","upgrade","premium","apps"}
    if section in generic: return True
    if path.lower() in ("api","download","downloads","upload","uploads","shared","files","folders"): return True
    # Unknown routes on other providers remain eligible for metadata inspection.
    return False

def candidate_from_result(row,domain):
    """Record search metadata; only explicit publication signals allow pre-review checks."""
    if not isinstance(row,dict): return None
    url=normalize_url(row.get("url"))
    if not url or not search_domain_match(domain,urllib.parse.urlsplit(url).hostname) or generic_provider_url(url): return None
    title=str(row.get("title") or "")[:300]
    snippet=str(row.get("content") or "")[:800]
    text=title+" "+snippet
    if BLOCK_SIGNAL.search(text): return None
    info=classification(title,url,snippet)
    kind=info["kind"]
    state="awaiting" if PUBLIC_SIGNAL.search(text) else "triage"
    # Avoid exposing raw share URLs embedded in a search-engine title.
    if state=="triage": title=re.sub(r"https?://[^\s]+","[link omitido]",title,flags=re.I)
    return {**info,"url":url,"title":title.strip() or "Mídia", "kind":kind,"provider":HOSTS[urllib.parse.urlsplit(url).hostname],"domain":domain,"state":state,"thumbnail_url":normalize_thumbnail(row.get("thumbnail") or row.get("thumbnail_url"),url) if state=="awaiting" else ""}

def non_media_extension(url):
    # Only an explicit path suffix, not words in a title or an unknown sharing URL.
    match=NON_MEDIA_EXT.search(urllib.parse.unquote(urllib.parse.urlsplit(url).path))
    return "Extensão "+match.group(0).lower() if match else ""

def non_media_type(content):
    return content in NON_MEDIA_TYPES or content.startswith(("audio/","font/","application/vnd.openxmlformats-officedocument.","application/vnd.oasis.opendocument."))

def excluded_url(db,url):
    digest=hashlib.sha256(url.encode()).hexdigest()
    return db.execute("SELECT reason FROM non_media WHERE digest=?",(digest,)).fetchone()

def exclude_url(db,url,reason):
    digest=hashlib.sha256(url.encode()).hexdigest()
    inserted=db.execute("INSERT OR IGNORE INTO non_media VALUES(?,?,?,?)",(digest,HOSTS[urllib.parse.urlsplit(url).hostname],reason,time.time())).rowcount
    db.execute("UPDATE media SET state='nonmedia',detail=? WHERE url=?",(reason,url))
    return inserted

def record_results(db,domain,rows):
    new=0; eligible=0; total=0; blocked=0; newly_blocked=0; invalid=0; unqualified=0; duplicates=0; triage=0
    for row in rows:
        if not isinstance(row,dict):
            invalid+=1; continue
        url=normalize_url(row.get("url"))
        if not url or not search_domain_match(domain,urllib.parse.urlsplit(url).hostname):
            invalid+=1; continue
        total+=1
        if excluded_url(db,url):
            blocked+=1
            continue
        reason=non_media_extension(url) or ("Página genérica do provedor, não é um link de mídia." if generic_provider_url(url) else "")
        if reason:
            blocked+=1
            newly_blocked+=exclude_url(db,url,reason)
            continue
        digest=hashlib.sha256(url.encode()).hexdigest()
        new+=db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)",(domain,digest)).rowcount
        c=candidate_from_result(row,domain)
        if c:
            state=c["state"]
            detail="Metadados do buscador; tipo não confirmado. Autorização pendente." if state=="triage" else ""
            inserted=db.execute("INSERT OR IGNORE INTO media(url,domain,provider,title,kind,source,state,created,thumbnail_url,detail) VALUES(?,?,?,?,?,'search',?,?,?,?)",(c["url"],domain,c["provider"],c["title"],c["kind"],state,time.time(),c["thumbnail_url"],detail)).rowcount
            if state=="awaiting":
                promoted=0 if inserted else db.execute("UPDATE media SET state='awaiting',title=?,kind=?,detail='' WHERE url=? AND state='triage'",(c["title"],c["kind"],c["url"])).rowcount
                eligible+=inserted+promoted
                duplicates+=1-inserted-promoted
            else:
                triage+=inserted
                duplicates+=1-inserted
            if inserted or (state=="awaiting" and promoted):
                db.execute("UPDATE media SET category=?,file_format=?,classification_source=? WHERE url=?",(c["category"],c["file_format"],c["classification_source"],c["url"]))
            elif c["category"]!="unknown":
                db.execute("UPDATE media SET kind=?,category=?,file_format=?,classification_source=? WHERE url=? AND source='search' AND state IN ('triage','awaiting') AND checked IS NULL AND category='unknown'",
                           (c["kind"],c["category"],c["file_format"],c["classification_source"],c["url"]))
            if c["thumbnail_url"]:
                db.execute("UPDATE media SET thumbnail_url=? WHERE url=? AND thumbnail_url=''",(c["thumbnail_url"],c["url"]))
        else: unqualified+=1
    return {"matched":total,"new":new,"eligible":eligible,"blocked":blocked,"newly_blocked":newly_blocked,"invalid":invalid,"unqualified":unqualified,"duplicates":duplicates,"triage":triage}

def add_manual(db,url,title,kind,authorized,thumbnail=""):
    if authorized is not True: raise ValueError("Confirme que você possui autorização para acessar e catalogar a mídia.")
    url=normalize_url(url)
    if not url: raise ValueError("Link HTTPS inválido, provedor não suportado ou chave MEGA ausente.")
    if excluded_url(db,url) or non_media_extension(url): raise ValueError("Link identificado como arquivo que não é foto ou vídeo.")
    if kind not in ("image","video","unknown","folder"): raise ValueError("Tipo inválido.")
    host=urllib.parse.urlsplit(url).hostname
    title=str(title or "").strip()[:300] or "Mídia"
    thumb=normalize_thumbnail(thumbnail,url)
    if thumbnail and not thumb: raise ValueError("Informe um link HTTPS de miniatura do mesmo provedor.")
    db.execute("""INSERT INTO media(url,domain,provider,title,kind,source,state,created,thumbnail_url,access_authorized)
        VALUES(?,?,?,?,?,'manual','awaiting',?,?,1)
        ON CONFLICT(url) DO UPDATE SET
        state=CASE WHEN media.state IN ('approved','available','pending') AND (media.manual_verified_at IS NOT NULL OR (media.verification_result='available' AND media.kind IN ('image','video') AND media.checked IS NOT NULL)) THEN media.state ELSE 'awaiting' END,
        title=excluded.title,kind=CASE WHEN media.verification_result='available' OR media.manual_verified_at IS NOT NULL THEN media.kind ELSE excluded.kind END,
        access_authorized=1,thumbnail_url=CASE WHEN excluded.thumbnail_url='' THEN media.thumbnail_url ELSE excluded.thumbnail_url END""",
        (url,host,HOSTS[host],title,kind,time.time(),thumb))

    mid=db.execute("SELECT id FROM media WHERE url=?",(url,)).fetchone()[0]
    update_classification(db,mid)

def authorize_triage(db,mid,authorized=False):
    if authorized is not True: raise ValueError("Confirme a autorização para consultar este link.")
    return db.execute("UPDATE media SET state='awaiting',access_authorized=1,checked=NULL,detail='Autorização confirmada; aguardando metadados.' WHERE id=? AND state='triage'",(mid,)).rowcount

def approval_ready(row,cfg,now=None):
    """A fresh automated media-type/availability indication, not proof of playback."""
    now=time.time() if now is None else now
    return bool(row["verification_result"]=="available" and row["kind"] in ("image","video")
                and row["checked"] is not None and row["checked"]>=now-cfg["recheck_days"]*86400)

def review(db,mid,approve,authorized=False,inspected=False,media_kind=None):
    if not approve: return db.execute("DELETE FROM media WHERE id=?",(mid,)).rowcount
    if authorized is not True: raise ValueError("Confirme a autorização.")
    row=db.execute("SELECT * FROM media WHERE id=? AND state='review'",(mid,)).fetchone()
    if not row: return 0
    if approval_ready(row,get_settings(db)):
        return db.execute("UPDATE media SET state='available',access_authorized=1 WHERE id=? AND state='review'",(mid,)).rowcount
    if inspected is not True:
        raise ValueError("Mídia sem verificação conclusiva ou recente. Inspecione o original ou envie para nova verificação.")
    if not row["access_authorized"] or row["checked"] is None or row["verification_result"] not in ("pending","available"):
        raise ValueError("Autorize a inspeção e aguarde a verificação inicial.")
    if media_kind not in ("image","video") or row["kind"]=="folder":
        raise ValueError("Confirme se o arquivo original é uma foto ou vídeo.")
    return db.execute("""UPDATE media SET state='approved',access_authorized=1,manual_verified_at=?,kind=?,
        category=CASE WHEN kind=? THEN category ELSE ? END,
        file_format=CASE WHEN kind=? THEN file_format ELSE '' END,
        metadata_mime=CASE WHEN kind=? THEN metadata_mime ELSE '' END,
        classification_source='Inspeção manual' WHERE id=? AND state='review'""",
        (time.time(),media_kind,media_kind,media_kind,media_kind,media_kind,mid)).rowcount

def requeue_review(db,mid,authorized=False):
    if authorized is not True: raise ValueError("Confirme a autorização para reverificar.")
    # Preserve the checked timestamp and provider cooldown; the normal worker schedules it.
    return db.execute("UPDATE media SET state='awaiting',access_authorized=1 WHERE id=? AND state='review'",(mid,)).rowcount

def search_cooldown(db):
    cfg=get_settings(db)
    return cfg.get("next_search_at",0),cfg.get("search_delay",0)

def save_search_timing(db,delay,now):
    for key,value in (("last_search",now),("next_search_at",now+delay),("search_delay",delay)):
        db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,json.dumps(value)))

def begin_search_attempt(db,timeout=None):
    """Sample once for every actual query; persist before contacting the Guard."""
    cfg=get_settings(db)
    delay=random.randint(cfg["interval_min"],cfg["interval_max"])
    now=time.time()
    save_search_timing(db,delay,now)
    # An interrupted request may still be running upstream. Reserve its timeout too.
    reserve=cfg["timeout"] if timeout is None else timeout
    db.execute("UPDATE settings SET value=? WHERE key='next_search_at'",(json.dumps(now+reserve+delay),))
    return delay

def finish_search_attempt(db,delay):
    # The full sampled interval starts after the response (including failures).
    save_search_timing(db,delay,time.time())

def active_search(db):
    return db.execute("SELECT * FROM search_runs WHERE phase!='complete' ORDER BY id DESC LIMIT 1").fetchone()

def begin_search(db):
    existing=active_search(db)
    if existing: return existing
    cfg=get_settings(db)
    domains=search_targets(cfg)
    cursor=cfg.get("cursor",0)%len(domains)
    now=time.time()
    rid=db.execute("INSERT INTO search_runs(phase,config,created,updated) VALUES('collecting',?,?,?)",
                   (json.dumps(cfg),now,now)).lastrowid
    for seq,domain in enumerate(domains[cursor:]+domains[:cursor]):
        db.execute("INSERT OR IGNORE INTO checkpoints(domain) VALUES(?)",(domain,))
        row=db.execute("SELECT * FROM checkpoints WHERE domain=?",(domain,)).fetchone()
        page,empty=(row["page"],row["empty"]) if row["resume_next"] else (1,0) if row["done"] or cfg["pages"] or cfg["time_range"] else (row["page"],row["empty"])
        db.execute("INSERT INTO search_targets(run_id,domain,seq,next_page,empty) VALUES(?,?,?,?,?)",(rid,domain,seq,page,empty))
        db.execute("UPDATE checkpoints SET page=?,empty=?,done=0 WHERE domain=?",(page,empty,domain))
    log(db,"search",f"Rodada {rid}: coleta iniciada.")
    return active_search(db)

def next_search_target(db,rid,cfg,now=None):
    """Advance in persisted batches: lower completed batch first, then original order."""
    return db.execute("SELECT * FROM search_targets WHERE run_id=? AND done=0 AND retry_at<=? ORDER BY CAST(collected / ? AS INTEGER),seq LIMIT 1",(rid,time.time() if now is None else now,cfg.get("batch_pages",DEFAULTS["batch_pages"]))).fetchone()

def pending_search_retry(db,rid):
    return db.execute("SELECT min(retry_at) FROM search_targets WHERE run_id=? AND done=0",(rid,)).fetchone()[0]

def postpone_target(db,rid,target,reason,now):
    """Finish this target for the current cycle, not the search itself."""
    db.execute("UPDATE search_targets SET done=1,deferred=1,retry_at=0,last_error=? WHERE run_id=? AND domain=?",
               (reason,rid,target["domain"]))
    db.execute("UPDATE checkpoints SET resume_next=1,done=0,page=? WHERE domain=?",(target["next_page"],target["domain"]))
    db.execute("UPDATE search_runs SET updated=? WHERE id=?",(now,rid))

def defer_search_target(db,rid,target,reason,now=None):
    now=time.time() if now is None else now
    failures=target["failures"]+1
    db.execute("UPDATE search_targets SET failures=?,last_error=? WHERE run_id=? AND domain=?",
               (failures,reason,rid,target["domain"]))
    if failures>=3:
        postpone_target(db,rid,target,reason,now)
        return None
    retry_at=now+min(900,60*2**min(failures-1,4))
    db.execute("UPDATE search_targets SET retry_at=? WHERE run_id=? AND domain=?",(retry_at,rid,target["domain"]))
    db.execute("UPDATE search_runs SET updated=? WHERE id=?",(now,rid))
    return retry_at

def relevant_search_url(row,domain):
    """Measure useful candidate paths rather than unrelated or navigation URLs."""
    if not isinstance(row,dict): return ""
    url=normalize_url(row.get("url"))
    if not url or not search_domain_match(split_target(domain)[0],urllib.parse.urlsplit(url).hostname): return ""
    if generic_provider_url(url) or non_media_extension(url): return ""
    if BLOCK_SIGNAL.search(str(row.get("title",""))+" "+str(row.get("content",""))): return ""
    return url

def record_engine_stats(db,rid,domain,data):
    hits={}
    for row in data.get("results",[]):
        if not isinstance(row,dict): continue
        names=row.get("engines",[])
        if not isinstance(names,list): names=[]
        names=names+[row.get("engine")]
        for name in {n.strip()[:80] for n in names if isinstance(n,str) and n.strip()}:
            entry=hits.setdefault(name,[0,0,0]);entry[0]+=1
            if relevant_search_url(row,domain): entry[1]+=1
    for warning in engine_warnings(data.get("unresponsive_engines")):
        hits.setdefault(warning["engine"],[0,0,0])[2]=1
    for name,(total,relevant,warnings) in hits.items():
        db.execute("""INSERT INTO search_engine_stats(run_id,engine,hits,relevant,pages,warnings) VALUES(?,?,?,?,?,?)
            ON CONFLICT(run_id,engine) DO UPDATE SET hits=hits+excluded.hits,relevant=relevant+excluded.relevant,pages=pages+excluded.pages,warnings=warnings+excluded.warnings""",
                   (rid,name,total,relevant,int(total>0),warnings))

def discovery_quality(db):
    run=db.execute("SELECT id FROM search_runs ORDER BY id DESC LIMIT 1").fetchone()
    if not run: return {"engines":[],"providers":[]}
    rid=run["id"]
    engines=[dict(r) for r in db.execute("SELECT engine,hits,relevant,pages,warnings FROM search_engine_stats WHERE run_id=? ORDER BY relevant DESC,hits DESC,engine",(rid,))]
    grouped={}
    for t in db.execute("SELECT domain,collected,deferred,stats_json FROM search_targets WHERE run_id=?",(rid,)):
        provider=HOSTS.get(split_target(t["domain"])[0].split("/",1)[0],"Outro")
        item=grouped.setdefault(provider,{"provider":provider,"pages":0,"raw":0,"eligible":0,"triage":0,"duplicates":0,"discarded":0,"deferred":0})
        item["pages"]+=t["collected"];item["deferred"]+=t["deferred"]
        counts=json.loads(t["stats_json"])
        for key in ("raw","eligible","triage","duplicates"): item[key]+=counts.get(key,0)
        item["discarded"]+=sum(counts.get(k,0) for k in ("blocked","invalid","unqualified"))
    return {"engines":engines,"providers":sorted(grouped.values(),key=lambda row:(-row["eligible"]-row["triage"],row["provider"]))}

def save_search_page(db,rid,target,data,cfg):
    """Persist one response and advance its position in the same durable transaction."""
    domain,page=target["domain"],target["next_page"]
    rows=data["results"]
    failures=engine_warnings(data.get("unresponsive_engines"))
    # Keep only bounded result metadata required for later classification, not media or search-engine HTML.
    fields={"url":2048,"title":300,"content":800,"thumbnail":2048,"thumbnail_url":2048}
    metadata=[{k:v[:limit] for k,limit in fields.items() if isinstance((v:=row.get(k)),str) and (k not in ("url","thumbnail","thumbnail_url") or len(v)<=limit)}
              for row in rows if isinstance(row,dict)]
    # Detect empty or repeated result sets without classifying or indexing links.
    urls=sorted({url for row in metadata if (url:=relevant_search_url(row,domain))})
    record_engine_stats(db,rid,domain,data)
    fingerprint=hashlib.sha256(json.dumps(urls).encode()).hexdigest()
    repeated=db.execute("SELECT 1 FROM search_pages WHERE run_id=? AND domain=? AND fingerprint=? LIMIT 1",(rid,domain,fingerprint)).fetchone() is not None
    now=time.time()
    db.execute("INSERT INTO search_pages(run_id,domain,page,received,payload,result_count,warnings,fingerprint) VALUES(?,?,?,?,?,?,?,?)",
               (rid,domain,page,now,json.dumps(metadata,ensure_ascii=False),len(rows),len(failures),fingerprint))
    empty=target["empty"]+1 if not urls or repeated else 0
    exhausted=empty>=cfg["empty_pages"]
    collected=target["collected"]+1
    limit=cfg.get("profile_pages",3) if split_target(domain)[1] else cfg["pages"]
    done=exhausted or (limit>0 and collected>=limit)
    db.execute("UPDATE search_targets SET next_page=?,collected=?,empty=?,done=?,retry_at=0,failures=0,last_error='' WHERE run_id=? AND domain=?",
               (page+1,collected,empty,int(done),rid,domain))
    db.execute("UPDATE checkpoints SET page=?,empty=?,done=?,checked=?,resume_next=0 WHERE domain=?",
               (page+1,empty,int(done),now,domain))
    db.execute("UPDATE search_runs SET updated=? WHERE id=?",(now,rid))
    warning_count=f" · {len(failures)} aviso"+("s" if len(failures)!=1 else "") if failures else ""
    log(db,"search",f"{domain} · página {page}: {len(rows)} resultados salvos{warning_count}.",warnings=failures)
    batch=cfg.get("batch_pages",DEFAULTS["batch_pages"])
    if not done and collected%batch==0 and db.execute("SELECT 1 FROM search_targets WHERE run_id=? AND domain!=? AND done=0 AND collected / ? < ? LIMIT 1",(rid,domain,batch,collected//batch)).fetchone():
        log(db,"search",f"{domain}: lote de {batch} páginas concluído. Próxima consulta; retomada na página {page+1}.")

def process_search_page(db,rid):
    """Commit catalog changes and completion marker together; replay after rollback is safe."""
    run=db.execute("SELECT phase,stats_json FROM search_runs WHERE id=?",(rid,)).fetchone()
    if not run or run["phase"] not in ("collecting","processing"):
        raise ValueError("Rodada não está ativa.")
    row=db.execute("SELECT p.* FROM search_pages p JOIN search_targets t ON t.run_id=p.run_id AND t.domain=p.domain WHERE p.run_id=? AND p.processed=0 ORDER BY t.seq,p.page LIMIT 1",(rid,)).fetchone()
    if not row: return False
    payload=json.loads(row["payload"])
    counts=record_results(db,split_target(row["domain"])[0],payload)
    counts["invalid"]+=max(0,row["result_count"]-len(payload))
    counts["raw"]=row["result_count"]
    target_stats=json.loads(db.execute("SELECT stats_json FROM search_targets WHERE run_id=? AND domain=?",(rid,row["domain"])).fetchone()[0])
    for key,value in counts.items(): target_stats[key]=target_stats.get(key,0)+value
    db.execute("UPDATE search_targets SET stats_json=? WHERE run_id=? AND domain=?",(json.dumps(target_stats),rid,row["domain"]))
    db.execute("UPDATE search_pages SET processed=1,payload=NULL WHERE run_id=? AND domain=? AND page=?",(rid,row["domain"],row["page"]))
    stats=json.loads(run["stats_json"])
    for key,value in counts.items(): stats[key]=stats.get(key,0)+value
    db.execute("UPDATE search_runs SET updated=?,stats_json=? WHERE id=?",(time.time(),json.dumps(stats),rid))
    log(db,"search",f"{row['domain']} · página {row['page']}: {counts['eligible']} na fila; {counts['triage']} em triagem; {counts['blocked']} excluídos (genéricos/lista negra); {counts['invalid']} inválidos ou fora do domínio; {counts['unqualified']} restritos; {counts['duplicates']} duplicados.")
    return True

def search_history(db):
    rows=[dict(r) for r in db.execute("""SELECT r.id,r.phase,r.created,r.updated,r.stats_json,
        (SELECT count(*) FROM search_pages p WHERE p.run_id=r.id) AS pages,
        (SELECT coalesce(sum(result_count),0) FROM search_pages p WHERE p.run_id=r.id) AS results,
        (SELECT count(*) FROM search_pages p WHERE p.run_id=r.id AND p.processed=1) AS processed,
        (SELECT count(*) FROM search_targets t WHERE t.run_id=r.id AND t.done=1 AND t.deferred=0) AS domains_done,
        (SELECT count(*) FROM search_targets t WHERE t.run_id=r.id AND t.deferred=1) AS domains_deferred,
        (SELECT count(*) FROM search_targets t WHERE t.run_id=r.id) AS domains_total
        FROM search_runs r ORDER BY r.id DESC LIMIT 10""")]
    for row in rows: row["stats"]=json.loads(row.pop("stats_json"))
    return rows

def finish_search(db,rid):
    db.execute("UPDATE search_runs SET phase='complete',updated=? WHERE id=?",(time.time(),rid))
    db.execute("DELETE FROM search_runs WHERE phase='complete' AND id NOT IN (SELECT id FROM search_runs WHERE phase='complete' ORDER BY id DESC LIMIT 10)")
    deferred=db.execute("SELECT count(*) FROM search_targets WHERE run_id=? AND deferred=1",(rid,)).fetchone()[0]
    log(db,"search",f"Rodada concluída com {deferred} consultas adiadas para o próximo ciclo." if deferred else "Rodada concluída.")

def available_guard_engines(info,config,now=None):
    """Select only currently enabled general engines from the Guard allowlist.
    The Guard itself remains authoritative for rate limits and suspensions.
    """
    now=time.time() if now is None else now
    allowed=set(n for n in info.get("allowed",[]) if isinstance(n,str))
    states={r.get("name"):r for r in info.get("providers",[]) if isinstance(r,dict)}
    interval=info.get("interval_seconds",15)
    if not isinstance(interval,(int,float)): interval=15
    selected=[]; families=set()
    for item in config.get("engines",[]):
        if not isinstance(item,dict): continue
        name=item.get("name")
        if not isinstance(name,str) or name not in allowed or not item.get("enabled") or "general" not in item.get("categories",[]): continue
        family=next((p for p in ("google","bing","brave","yandex","yahoo","duckduckgo","qwant","startpage","naver","360search","mwmbl") if name==p or name.startswith(p+" ") or name.startswith(p+".")),name)
        state=states.get(family,{})
        if family in families or state.get("blocked_until",0)>now or now-state.get("last_start",0)<interval: continue
        selected.append(name);families.add(family)
    return selected

def guard_search(cfg,domain,page):
    domain,profile=split_target(domain)
    terms=" ".join(t for t in (cfg["terms"],SEARCH_PROFILES.get(profile,"")) if t)
    params={"q":"site:"+("https://"+domain if "/" in domain else domain)+(" "+terms if terms else ""),"format":"json","categories":"general","language":cfg["language"],"pageno":str(page),"safesearch":"1"}
    if cfg["time_range"]: params["time_range"]=cfg["time_range"]
    conn=http.client.HTTPConnection("127.0.0.1",cfg["guard_port"],timeout=cfg["timeout"])
    try:
        # Fail closed if the configured service is not the expected Guard API.
        conn.request("GET","/status")
        status=conn.getresponse()
        raw=status.read(500_001)
        if status.status!=200 or len(raw)>500_000: raise RuntimeError("Guard indisponível")
        info=json.loads(raw)
        if not isinstance(info.get("allowed"),list) or not isinstance(info.get("providers"),list): raise RuntimeError("A porta não corresponde ao Guard")
        hold=info.get("safety_hold")
        if isinstance(hold,dict) and isinstance(hold.get("until"),(int,float)) and hold["until"]>time.time():
            return {"results":[],"unresponsive_engines":[["guard","safety hold"]],"guard_hold_until":hold["until"]}
        conn.close()
        if cfg.get("_retry_available_engines"):
            conn.request("GET","/config")
            response=conn.getresponse()
            raw=response.read(500_001)
            if response.status!=200 or len(raw)>500_000: raise RuntimeError("Configuração do Guard indisponível")
            config=json.loads(raw)
            if not isinstance(config,dict) or not isinstance(config.get("engines"),list): raise RuntimeError("Configuração do Guard inválida")
            selected=available_guard_engines(info,config)
            if not selected:
                return {"results":[],"unresponsive_engines":[["guard","no eligible general engines"]]}
            params["engines"]=",".join(selected)
            conn.close()
        conn.request("GET","/search?"+urllib.parse.urlencode(params))
        resp=conn.getresponse()
        raw=resp.read(4_000_001)
        if resp.status!=200 or len(raw)>4_000_000: raise RuntimeError("Consulta rejeitada pelo Guard")
        data=json.loads(raw)
        if not isinstance(data.get("results"),list): raise RuntimeError("Resposta inválida")
        return data
    finally: conn.close()

def engine_warnings(value):
    """Normalize SearXNG/Guard engine warnings without guessing unknown reasons."""
    translated={
        "access denied":"Acesso negado", "too many requests":"Limite de requisições",
        "too many request":"Limite de requisições", "timeout":"Tempo limite excedido",
        "captcha":"CAPTCHA", "parsing error":"Erro ao interpretar resposta",
        "unexpected crash":"Falha interna do buscador", "http error":"Erro HTTP",
        "ssl error: certificate validation has failed":"Certificado SSL inválido",
        "busy":"Ocupado", "unavailable":"Indisponível", "no eligible general engines":"Nenhum buscador geral liberado",
    }
    if not isinstance(value,(list,tuple)): return []
    warnings=[]
    for entry in value:
        if not isinstance(entry,(list,tuple)) or len(entry)<2: continue
        engine,reason=entry[:2]
        if not isinstance(engine,str) or not isinstance(reason,str): continue
        engine=" ".join(engine.split())[:80]
        reason=" ".join(reason.split())[:180]
        if not engine: continue
        lower=reason.lower()
        until=re.fullmatch(r"guard: suspended until (\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})Z",reason,re.I)
        if until:
            item={"engine":engine,"reason":"Suspenso pelo Guard","until":until.group(1)+"T"+until.group(2)+"Z"}
        elif lower.startswith("suspended:"):
            detail=reason.split(":",1)[1].strip()
            item={"engine":engine,"reason":"Suspenso: "+translated.get(detail.lower(),detail)}
        else:
            item={"engine":engine,"reason":translated.get(lower,reason or "Motivo não informado")}
        if item not in warnings: warnings.append(item)
    return warnings

def log(db,kind,msg,warnings=None):
    db.execute("INSERT INTO activity(ts,kind,message,warnings_json) VALUES(?,?,?,?)",
               (time.time(),kind,str(msg)[:350],json.dumps(warnings or [],ensure_ascii=False)))
    db.execute("DELETE FROM activity WHERE (kind='validation')=? AND id NOT IN (SELECT id FROM activity WHERE (kind='validation')=? ORDER BY id DESC LIMIT 500)",(kind=="validation",kind=="validation"))

# Metadata APIs only. Never request a download endpoint, follow redirects, or open child items.
METADATA_HOSTS={"pixeldrain.com","api.pcloud.com","eapi.pcloud.com","cloud-api.yandex.net"}
MAX_METADATA_BYTES=128*1024

def metadata_json(host,path,timeout):
    if host not in METADATA_HOSTS: raise ValueError("Host de metadados inválido")
    conn=http.client.HTTPSConnection(host,443,timeout=timeout)
    try:
        conn.request("GET",path,headers={"Accept":"application/json","User-Agent":"SpiderPics/0.1 (manual metadata)"})
        response=conn.getresponse()
        if response.status!=200:
            wait=retry_after_seconds(response.getheader("Retry-After")) if response.status in (401,403,429,503) else 0
            return response.status,{"retry_after":wait} if wait else None
        content=(response.getheader("Content-Type") or "").split(";",1)[0].strip().lower()
        if content not in ("application/json","text/json"): return 200,None
        raw=response.read(MAX_METADATA_BYTES+1)
        if len(raw)>MAX_METADATA_BYTES: return 200,None
        result=json.loads(raw)
        return 200,result if isinstance(result,dict) else None
    finally: conn.close()

def metadata_value(provider,name,mime,size,folder=False,thumbnail="",category=None,restricted=False):
    name=" ".join(name.split())[:300] if isinstance(name,str) else ""
    mime=mime.split(";",1)[0].strip().lower()[:120] if isinstance(mime,str) else ""
    if isinstance(size,str) and re.fullmatch(r"[0-9]{1,19}",size): size=int(size)
    if type(size) is not int or not 0<=size<=9223372036854775807: size=None
    kind="unknown"
    if folder or mime=="application/vnd.google-apps.folder": kind="folder"
    elif mime.startswith("image/"): kind="image"
    elif mime.startswith("video/"): kind="video"
    elif non_media_type(mime) or mime in ("application/vnd.google-apps.document","application/vnd.google-apps.spreadsheet","application/vnd.google-apps.presentation","application/vnd.google-apps.form","application/vnd.google-apps.drawing"): kind="nonmedia"
    elif mime in ("","application/octet-stream") and type(category) is int:
        if category==1: kind="image"
        elif category==2: kind="video"
        elif category in (3,4,5): kind="nonmedia"
    if kind=="folder": state,detail="pending","Pasta identificada; conteúdo não catalogado."
    elif kind=="nonmedia": state,detail="nonmedia",mime if mime and mime!="application/octet-stream" else "Categoria não-mídia do provedor"
    elif kind in ("image","video"):
        state="pending" if restricted else "available"
        detail="Tipo confirmado; acesso ao arquivo não confirmado." if restricted else mime or "Tipo confirmado pelo provedor."
    else: state,detail="pending","Tipo não confirmado pelos metadados."
    return {"state":state,"kind":kind,"detail":detail,"metadata_source":provider,"metadata_name":name,"metadata_mime":mime,"metadata_size":size,"thumbnail":thumbnail}

def retry_after_seconds(value):
    try:
        if not value: return 0
        seconds=int(value) if str(value).isdigit() else int(parsedate_to_datetime(value).timestamp()-time.time())
        return max(0,min(seconds,365*86400))
    except (TypeError,ValueError,OverflowError): return 0

def metadata_error(provider,status,retry_after=0):
    return {"state":"pending","kind":None,"detail":f"{provider}: metadados indisponíveis (HTTP {status})."+(f" Retry-After: {retry_after}s." if retry_after else ""),"metadata_source":provider}

MAX_HTML_BYTES=128*1024
DRIVE_VIEWER=re.compile(r"/file/d/[A-Za-z0-9_-]{1,150}(?:/(?:view|preview))?/?")

class ViewerHead(HTMLParser):
    """Read ordinary document-head metadata; never execute scripts or inspect body."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head=True
        self.in_title=False
        self.title=[]
        self.meta={}
    def handle_starttag(self,tag,attrs):
        if tag=="body": self.in_head=False
        if not self.in_head: return
        if tag=="title": self.in_title=True
        if tag=="meta":
            values=dict(attrs)
            key=(values.get("property") or values.get("name") or "").lower()
            if key in ("og:title","twitter:title","og:type","og:video:type","og:image","twitter:image"):
                value=values.get("content") or ""
                if value and key not in self.meta: self.meta[key]=value[:2048] if key in ("og:image","twitter:image") else value[:300]
    def handle_endtag(self,tag):
        if tag=="title": self.in_title=False
        if tag=="head": self.in_head=False
    def handle_data(self,data):
        if self.in_head and self.in_title and sum(map(len,self.title))<500:
            self.title.append(data[:500])

def viewer_hints(raw,include_thumbnail=False,provider="Google Drive"):
    parser=ViewerHead()
    parser.feed(raw.decode("utf-8",errors="replace"))
    parser.close()
    thumbnail=parser.meta.get("og:image") or parser.meta.get("twitter:image") or ""
    def result(name,kind): return (name,kind,thumbnail) if include_thumbnail else (name,kind)
    names=[]
    for value in (parser.meta.get("og:title",""),parser.meta.get("twitter:title",""),"".join(parser.title)):
        name=re.sub(r"\s*[-–|]\s*"+re.escape(provider)+r"\s*$","",value,flags=re.I)
        name=" ".join(name.split())[:300]
        if name: names.append(name)
    for name in names:
        if re.search(IMAGE_EXT,name,re.I):
            return result(name,"image")
        if re.search(VIDEO_EXT,name,re.I):
            return result(name,"video")
    if parser.meta.get("og:type","").lower().startswith("video") and parser.meta.get("og:video:type","").lower().startswith("video/"):
        return result(names[0] if names else "","video")
    return result(names[0] if names else "","unknown")

def read_drive_viewer(url,timeout):
    """Read a capped HTML head only, from a known file viewer, never a download path."""
    u=urllib.parse.urlsplit(url)
    if normalize_url(url) is None or u.hostname!="drive.google.com" or not DRIVE_VIEWER.fullmatch(u.path):
        raise ValueError("Página de visualização inválida")
    # Only retain the original supplied resource key if present; no download flags.
    rk=urllib.parse.parse_qs(u.query).get("resourcekey",[""])[0]
    path=u.path+("?" + urllib.parse.urlencode({"resourcekey":rk}) if re.fullmatch(r"[A-Za-z0-9_-]{1,150}",rk) else "")
    conn=http.client.HTTPSConnection("drive.google.com",443,timeout=timeout)
    try:
        conn.request("GET",path,headers={"Accept":"text/html, application/xhtml+xml","User-Agent":"SpiderPics/0.1 (manual viewer metadata)"})
        response=conn.getresponse()
        content=(response.getheader("Content-Type") or "").split(";",1)[0].strip().lower()
        disposition=(response.getheader("Content-Disposition") or "").lower()
        if response.status!=200:
            wait=retry_after_seconds(response.getheader("Retry-After")) if response.status in (401,403,429,503) else 0
            return response.status,{"retry_after":wait} if wait else None
        if content not in ("text/html","application/xhtml+xml") or "attachment" in disposition:
            return response.status,None
        raw=response.read(MAX_HTML_BYTES)
        return 200,viewer_hints(raw,include_thumbnail=True)
    finally: conn.close()

def google_viewer_metadata(url,timeout):
    u=urllib.parse.urlsplit(url)
    if re.fullmatch(r"/drive/(?:u/[0-9]+/)?folders/[A-Za-z0-9_-]+/?",u.path):
        return metadata_value("Google Drive (URL)","","",None,folder=True)
    if not DRIVE_VIEWER.fullmatch(u.path): return None
    state,detail=validate_link(url,timeout)
    if state in ("available","nonmedia"):
        data=metadata_value("HTTP HEAD","",detail,None)
        data.update(state=state,detail=detail)
        return data
    if state!="pending" or detail!="Página HTML acessível; tipo de mídia não confirmado":
        return {"state":state,"kind":None,"detail":detail,"metadata_source":"HTTP HEAD"}
    status,hints=read_drive_viewer(url,timeout)
    if status!=200: return metadata_error("Google Drive (HTML)",status,(hints or {}).get("retry_after",0))
    if hints is None:
        return {"state":"pending","kind":None,"detail":"Google Drive: página de visualização não confirmada.","metadata_source":"Google Drive (HTML)"}
    name,kind=hints[:2]
    thumb=normalize_thumbnail(hints[2],url) if len(hints)>2 else ""
    if re.search(r"sign[ -]?in|fazer login|acesso negado|access denied|captcha|too many requests",name,re.I) and kind=="unknown":
        return {"state":"pending","kind":None,"detail":"Google Drive: acesso ou autenticação exigida pela página.","metadata_source":"Google Drive (HTML)","blocked":"access"}
    # A viewer title or video preview hint suggests a type; never confirms file bytes.
    detail={"image":"Título ou metadados HTML sugerem foto; tipo não confirmado.",
            "video":"Título ou metadados HTML sugerem vídeo; tipo não confirmado."}.get(kind,"Página acessível; tipo não identificado.")
    return {"state":"pending","kind":kind,"detail":detail,"metadata_source":"Google Drive (HTML)","metadata_name":name,"metadata_mime":"","metadata_size":None,"thumbnail":thumb,"head_checked":True}

# Only known file/share viewer routes: no downloads, folder traversal, or redirects.
HTML_VIEWERS={
    "MediaFire":r"/file/[A-Za-z0-9_-]+(?:/[^/]+){0,2}/?",
    "Dropbox":r"/(?:s/[A-Za-z0-9_-]+|scl/fi/[A-Za-z0-9_-]+)(?:/[^/]+)?/?",
    "4shared":r"/(?:photo|video|file)/[A-Za-z0-9_-]+(?:/[^/]+)?/?",
    "Box":r"/s/[A-Za-z0-9_-]+/?",
    "GoFile":r"/d/[A-Za-z0-9_-]+/?",
}

def read_share_viewer(url,timeout):
    u=urllib.parse.urlsplit(url)
    provider=HOSTS.get(u.hostname)
    pattern=HTML_VIEWERS.get(provider)
    if not normalize_url(url) or not pattern or not re.fullmatch(pattern,u.path):
        raise ValueError("Rota de visualização não reconhecida")
    # Keep only the explicitly supplied Dropbox viewing key, never raw/download flags.
    params=urllib.parse.parse_qs(u.query)
    key=params.get("rlkey",[""])[0]
    query=urllib.parse.urlencode({"rlkey":key}) if provider=="Dropbox" and re.fullmatch(r"[A-Za-z0-9_-]{1,150}",key) else ""
    conn=http.client.HTTPSConnection(u.hostname,443,timeout=timeout)
    try:
        conn.request("GET",u.path+("?" + query if query else ""),headers={"Accept":"text/html, application/xhtml+xml","User-Agent":"SpiderPics/0.1 (viewer metadata)"})
        response=conn.getresponse()
        if response.status!=200:
            retry=retry_after_seconds(response.getheader("Retry-After"))
            return response.status,{"retry_after":retry} if retry else None
        mime=(response.getheader("Content-Type") or "").split(";",1)[0].strip().lower()
        if mime not in ("text/html","application/xhtml+xml") or "attachment" in (response.getheader("Content-Disposition") or "").lower():
            return 200,None
        return 200,viewer_hints(response.read(MAX_HTML_BYTES),include_thumbnail=True,provider=provider)
    finally: conn.close()

def share_viewer_metadata(url,timeout,provider):
    u=urllib.parse.urlsplit(url)
    if not re.fullmatch(HTML_VIEWERS[provider],u.path): return None
    state,detail=validate_link(url,timeout)
    if state in ("available","nonmedia"):
        data=metadata_value("HTTP HEAD","",detail,None);data.update(state=state,detail=detail)
        return data
    if state!="pending" or detail!="Página HTML acessível; tipo de mídia não confirmado":
        return {"state":state,"kind":None,"detail":detail,"metadata_source":"HTTP HEAD"}
    status,hints=read_share_viewer(url,timeout)
    source=provider+" (HTML)"
    if status!=200: return metadata_error(source,status,(hints or {}).get("retry_after",0))
    if not hints: return {"state":"pending","kind":None,"detail":"Página de visualização não confirmada.","metadata_source":source}
    name,kind,thumb=hints
    if kind=="unknown" and re.search(r"sign[ -]?in|fazer login|acesso negado|access denied|captcha|too many requests",name,re.I):
        return {"state":"pending","kind":None,"detail":"Acesso ou autenticação exigida pela página.","metadata_source":source,"blocked":"access"}
    return {"state":"pending","kind":kind,"detail":"Metadados HTML sugerem foto/vídeo; tipo não confirmado." if kind in ("image","video") else "Página acessível; tipo não identificado.",
            "metadata_source":source,"metadata_name":name,"metadata_mime":"","metadata_size":None,"thumbnail":normalize_thumbnail(thumb,url) if kind in ("image","video") else "","head_checked":True}

def provider_metadata(url,timeout):
    """Retrieve only metadata for one eligible link. None means use HEAD fallback."""
    if normalize_url(url) is None: raise ValueError("Link inválido")
    u=urllib.parse.urlsplit(url)
    provider=HOSTS[u.hostname]
    try:
        if provider=="Google Drive":
            return google_viewer_metadata(url,timeout)
        if provider in HTML_VIEWERS:
            return share_viewer_metadata(url,timeout,provider)
        if provider=="Pixeldrain":
            match=re.fullmatch(r"/(?:u|api/file)/([A-Za-z0-9]{1,32})/?",u.path)
            if not match: return None
            file_id=match.group(1)
            status,data=metadata_json("pixeldrain.com","/api/file/"+file_id+"/info",timeout)
            if status!=200: return metadata_error(provider,status,(data or {}).get("retry_after",0))
            if not data or data.get("success") is not True or data.get("id")!=file_id: return None
            thumb="/file/"+file_id+"/thumbnail"
            preview="https://pixeldrain.com/api"+thumb if data.get("thumbnail_href")==thumb else ""
            result=metadata_value(provider,data.get("name"),data.get("mime_type"),data.get("size"),thumbnail=preview,restricted=bool(data.get("availability")) or data.get("can_download") is False)
            availability=str(data.get("availability") or "").lower()
            if re.search(r"rate.limit|captcha|required|hotlink|download.limit|transfer.limit|concurrent",availability):
                result["detail"]="Pixeldrain: acesso limitado pelo provedor."
                result["blocked"]="rate" if "limit" in availability else "access"
            return result
        if provider=="pCloud":
            if u.path.rstrip("/")!="/publink/show": return None
            code=urllib.parse.parse_qs(u.query).get("code",[""])[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,150}",code): return None
            host="eapi.pcloud.com" if u.hostname=="e.pcloud.link" else "api.pcloud.com"
            status,data=metadata_json(host,"/showpublink?"+urllib.parse.urlencode({"code":code}),timeout)
            if status!=200: return metadata_error(provider,status,(data or {}).get("retry_after",0))
            if not data: return None
            if data.get("result")!=0: return {"state":"pending","kind":None,"detail":"pCloud: metadados não disponíveis.","metadata_source":provider}
            item=data.get("metadata")
            if not isinstance(item,dict): return None
            # API may include children. Never iterate or save them.
            return metadata_value(provider,item.get("name"),item.get("contenttype"),item.get("size"),folder=item.get("isfolder") is True,category=item.get("category"))
        if provider=="Yandex Disk":
            if not re.fullmatch(r"/(?:d|i)/[A-Za-z0-9_-]{1,150}/?",u.path): return None
            fields="name,mime_type,size,type"
            status,data=metadata_json("cloud-api.yandex.net","/v1/disk/public/resources?"+urllib.parse.urlencode({"public_key":url,"fields":fields,"limit":0}),timeout)
            if status!=200: return metadata_error(provider,status,(data or {}).get("retry_after",0))
            if not data or data.get("type") not in ("file","dir"): return None
            return metadata_value(provider,data.get("name"),data.get("mime_type"),data.get("size"),folder=data.get("type")=="dir")
    except (OSError,http.client.HTTPException,ValueError) as exc:
        return {"state":"pending","kind":None,"detail":provider+f": falha temporária na API de metadados ({type(exc).__name__}).","metadata_source":provider}
    return None

def validate_link(url,timeout):
    """HEAD only; no downloads, redirects, authentication or folder traversal."""
    u=urllib.parse.urlsplit(url)
    if normalize_url(url) is None: raise ValueError("Link inválido")
    if u.hostname in ("mega.nz","mega.co.nz"):
        return "pending","MEGA: chave fornecida; confirme a mídia no site original."
    # Fixed, exact provider hosts only. http.client does not follow redirects.
    c=http.client.HTTPSConnection(u.hostname,443,timeout=timeout)
    try:
        c.request("HEAD",u.path+("?" + u.query if u.query else ""),headers={"User-Agent":"SpiderPics/0.1 (manual link check)","Accept":"*/*"})
        r=c.getresponse()
        code=r.status; content=(r.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if code in (404,410): return "unavailable",f"HTTP {code}"
        if code in (401,403,429,451,503):
            wait=retry_after_seconds(r.getheader("Retry-After"))
            return "pending",f"HTTP {code}; acesso não confirmado"+(f" · Retry-After: {wait}s" if wait else "")
        if 200<=code<300:
            if content.startswith(("image/","video/")): return "available",content
            if non_media_type(content): return "nonmedia",content
            if content in ("text/html","application/xhtml+xml"): return "pending","Página HTML acessível; tipo de mídia não confirmado"
            return "pending","Tipo de mídia não confirmado"
        if 300<=code<400: return "pending","Redirecionamento; abra no provedor para verificar"
        return "pending",f"HTTP {code}; não confirmado"
    finally: c.close()

def validate_approved(db,mid,timeout):
    row=db.execute("SELECT * FROM media WHERE id=? AND state IN ('awaiting','approved','available','pending')",(mid,)).fetchone()
    if not row: raise ValueError("Mídia não elegível para verificação.")
    precheck=row["state"]=="awaiting"
    banned=excluded_url(db,row["url"])
    reason=banned["reason"] if banned else ("Página genérica do provedor, não é um link de mídia." if precheck and generic_provider_url(row["url"]) else non_media_extension(row["url"]))
    metadata=None
    if reason:
        state,detail="nonmedia",reason
    else:
        metadata=provider_metadata(row["url"],timeout)
        if metadata is not None:
            state,detail=metadata["state"],metadata["detail"]
            if metadata.get("kind")=="unknown" and "metadata_name" in metadata and not metadata.get("head_checked"):
                try:
                    fallback_state,fallback_detail=validate_link(row["url"],timeout)
                    if fallback_state in ("available","nonmedia"):
                        state,detail=fallback_state,fallback_detail
                        metadata["kind"]=("image" if detail.startswith("image/") else "video") if state=="available" else "nonmedia"
                        metadata["metadata_mime"]=detail
                        metadata["metadata_source"]+=" + HTTP HEAD"
                    elif re.search(r"HTTP (401|403|429|451|503)\b",fallback_detail):
                        state,detail=fallback_state,fallback_detail
                except (OSError,http.client.HTTPException,ValueError):
                    pass
        else:
            try: state,detail=validate_link(row["url"],timeout)
            except (OSError,http.client.HTTPException,ValueError) as exc: state,detail="pending",f"Falha temporária na consulta de metadados ({type(exc).__name__})"
    # Only definitive responses from the share URL itself count as missing.
    # A single 404 may be transient; require another check after the normal retry interval.
    if state=="unavailable" and detail in ("HTTP 404","HTTP 410"):
        confirmed=(row["verification_result"]=="missing" and row["checked"] is not None and time.time()-row["checked"]>=get_settings(db)["retry_hours"]*3600)
        if detail=="HTTP 410" or confirmed:
            db.execute("DELETE FROM media WHERE id=?",(mid,))
            return {"state":"removed","detail":detail+"; indisponibilidade confirmada, link removido. Pode ser redescoberto.","blocked":None}
        db.execute("UPDATE media SET state=?,checked=?,detail=?,verification_result='missing' WHERE id=?",
                   ("awaiting" if precheck else "pending",time.time(),"HTTP 404; aguardando nova verificação para confirmar.",mid))
        return {"state":"awaiting" if precheck else "pending","detail":"HTTP 404; aguardando nova verificação para confirmar.","blocked":None}
    if state=="unavailable":
        state,detail="pending","Indisponibilidade não conclusiva; "+detail
    if metadata:
        kind=metadata.get("kind")
        if kind and kind!="nonmedia":
            # Unknown metadata must not erase a previous confirmed type.
            if kind!="unknown" or not (row["metadata_mime"].startswith(("image/","video/")) or row["kind"]=="folder" or row["manual_verified_at"] is not None):
                db.execute("UPDATE media SET kind=? WHERE id=?",(kind,mid))
        if "metadata_name" in metadata:
            db.execute("UPDATE media SET metadata_source=?,metadata_name=?,metadata_mime=?,metadata_size=? WHERE id=?",
                       (metadata["metadata_source"],metadata["metadata_name"],metadata["metadata_mime"],metadata["metadata_size"],mid))
            thumb=metadata.get("thumbnail","")
            if thumb and kind in ("image","video") and not metadata.get("blocked") and state in ("available","pending"):
                db.execute("UPDATE media SET thumbnail_url=? WHERE id=?",(thumb,mid))
    if state=="nonmedia":
        exclude_url(db,row["url"],detail)
        detail="Lista negra: "+detail
    elif state=="available" and not metadata:
        # HEAD confirms the actual type rather than trusting the initial title.
        kind="image" if detail.startswith("image/") else "video"
        db.execute("UPDATE media SET kind=?,metadata_source='HTTP HEAD',metadata_mime=? WHERE id=?",(kind,detail,mid))
    if metadata and "metadata_name" not in metadata:
        db.execute("UPDATE media SET metadata_source=? WHERE id=? AND metadata_source='' ",(metadata["metadata_source"],mid))
    if state!="nonmedia":
        confirmed=metadata.get("kind") if metadata else None
        update_classification(db,mid,confirmed if confirmed in ("image","video","folder") else None)
    verification_result=state
    blocked=metadata.get("blocked") if metadata else None
    if precheck and state!="nonmedia":
        current=db.execute("SELECT kind FROM media WHERE id=?",(mid,)).fetchone()
        if current is None: return {"state":"removed","detail":"Item removido durante a verificação.","blocked":None}
        kind=current["kind"]
        temporary=bool(blocked or re.search(r"HTTP (401|403|429|451|5[0-9][0-9])\b|falha temporária|metadados não disponíveis|metadados indisponíveis",detail,re.I))
        if temporary: state="awaiting"
        elif kind=="folder": state="candidate_folder"
        else:
            state="review"
            if verification_result=="available": detail="Tipo confirmado: "+detail
            else: detail="Não confirmado: "+detail
    db.execute("UPDATE media SET state=?,checked=?,detail=?,verification_result=? WHERE id=?",(state,time.time(),detail,verification_result,mid))
    return {"state":state,"detail":detail,"blocked":blocked}

def validation_deadline(db):
    cfg=get_settings(db)
    return cfg.get("validation_next_at",0),cfg.get("validation_delay",0)

def validation_timing(db,delay,deadline):
    for key,value in (("validation_next_at",deadline),("validation_delay",delay)):
        db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,json.dumps(value)))

def begin_validation_attempt(db,cfg):
    delay=random.randint(cfg["interval_min"],cfg["interval_max"])
    # Some viewers require two metadata requests; allow their timeouts after an interruption.
    validation_timing(db,delay,time.time()+2*cfg["validation_timeout"]+delay)
    return delay

def next_validation_item(db,cfg,now=None):
    if now is None: now=time.time()
    return db.execute("""SELECT id,provider,domain FROM media m
        WHERE state IN ('awaiting','approved','pending','available')
        AND (checked IS NULL OR checked<=? - CASE WHEN state='available' THEN ? ELSE ? END)
        AND NOT EXISTS (SELECT 1 FROM validation_blocks b WHERE b.provider=m.provider AND b.until>?)
        ORDER BY CASE WHEN state='awaiting' THEN 0 ELSE 1 END,checked IS NOT NULL,CASE WHEN kind IN ('image','video') THEN 0 ELSE 1 END,checked,id LIMIT 1""",
        (now,cfg["recheck_days"]*86400,cfg["retry_hours"]*3600,now)).fetchone()

def validation_queue(db,cfg,now=None):
    now=time.time() if now is None else now
    row=db.execute("""SELECT count(*) AS total,
        coalesce(sum(CASE WHEN b.provider IS NOT NULL THEN 1 ELSE 0 END),0) AS suspended,
        coalesce(sum(CASE WHEN b.provider IS NULL AND (m.checked IS NULL OR m.checked<=?) THEN 1 ELSE 0 END),0) AS ready
        FROM media m LEFT JOIN validation_blocks b ON b.provider=m.provider AND b.until>?
        WHERE m.state='awaiting'""",(now-cfg["retry_hours"]*3600,now)).fetchone()
    counts=dict(row)
    counts["retry"]=counts["total"]-counts["suspended"]-counts["ready"]
    counts["triage"]=db.execute("SELECT count(*) FROM media WHERE state='triage'").fetchone()[0]
    return counts

def validation_block(db,provider,now=None):
    return db.execute("SELECT * FROM validation_blocks WHERE provider=? AND until>?",(provider,time.time() if now is None else now)).fetchone()

def record_validation_block(db,provider,result,cfg):
    detail=result["detail"]
    code=re.search(r"HTTP (401|403|429|451|503)\b",detail)
    wait_match=re.search(r"Retry-After: (\d+)s",detail)
    retry_after=int(wait_match.group(1)) if wait_match else 0
    blocked=result.get("blocked")
    if code and code.group(1)=="429": blocked="rate"
    elif code and code.group(1) in ("401","403","451"): blocked="access"
    elif code and code.group(1)=="503" and retry_after: blocked="rate"
    if blocked not in ("rate","access"): return None
    hours=cfg["validation_rate_hours"] if blocked=="rate" else cfg["validation_block_hours"]
    until=time.time()+max(hours*3600,retry_after)
    reason="Limite de requisições" if blocked=="rate" else "Acesso bloqueado"
    db.execute("INSERT INTO validation_blocks VALUES(?,?,?) ON CONFLICT(provider) DO UPDATE SET until=max(until,excluded.until),reason=excluded.reason",(provider,until,reason))
    row=validation_block(db,provider)
    log(db,"validation",f"{provider}: {reason}; verificação suspensa.",warnings=[{"engine":provider,"reason":reason,"until":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(row["until"]))}])
    return row["until"]
