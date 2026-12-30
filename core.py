"""Discovery and metadata catalogue. No downloads or automatic collection expansion."""
import hashlib
import http.client
import json
import re
import sqlite3
import time
import urllib.parse
from pathlib import Path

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
DEFAULTS = {
    "interval": 90, "timeout": 35, "pages": 10, "empty_pages": 2,
    "language": "all", "time_range": "", "guard_port": 8890,
    "domains": SEARCH_DOMAINS.copy(), "terms": "",
    "validation_timeout": 20, "recheck_days": 7, "retry_hours": 24,
}
IMAGE_EXT = r"\.(?:jpg|jpeg|png|webp|gif|avif|bmp|tiff?)(?:$|[\s?#])"
VIDEO_EXT = r"\.(?:mp4|m4v|webm|mov|mkv|avi|mpeg|mpg)(?:$|[\s?#])"
# Positive publication/rights signals. A search-index entry alone is not consent.
PUBLIC_SIGNAL = re.compile(r"\b(?:creative commons|cc[- ]by(?:[- ]sa)?|cc0|public domain|dom[ií]nio p[uú]blico|dominio publico|openly licensed|open access|official public|published for public|public gallery|galeria p[uú]blica|galer[ií]a p[uú]blica|public photo (?:album|collection)|public video collection|free to reuse|licensed media)\b", re.I)
MEDIA_WORDS = re.compile(r"\b(?:photo(?:s|graphy|graphs)?|image[s]?|foto[s]?|imagen(?:es)?|image[ns]?|imagens|picture[s]?|video[s]?|v[ií]deo[s]?|gallery|galeria)\b", re.I)
BLOCK_SIGNAL = re.compile(r"\b(?:private|confidential|leaked|nonconsensual|revenge porn|privad[oa]s?|confidencial|vazad[oa]s?|leak[s]?)\b", re.I)

def db_open(path):
    db=sqlite3.connect(path,timeout=10)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    return db

def initialize(path):
    with db_open(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS checkpoints(domain TEXT PRIMARY KEY,page INTEGER NOT NULL DEFAULT 1,empty INTEGER NOT NULL DEFAULT 0,checked REAL,done INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS seen(domain TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(domain,digest));
        CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY,url TEXT NOT NULL UNIQUE,domain TEXT NOT NULL,provider TEXT NOT NULL,title TEXT NOT NULL,kind TEXT NOT NULL,source TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,checked REAL,detail TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY,ts REAL NOT NULL,kind TEXT NOT NULL,message TEXT NOT NULL);
        """)
        if "thumbnail_url" not in {r["name"] for r in db.execute("PRAGMA table_info(media)")}:
            db.execute("ALTER TABLE media ADD COLUMN thumbnail_url TEXT NOT NULL DEFAULT ''")
        for k,v in DEFAULTS.items():
            db.execute("INSERT OR IGNORE INTO settings VALUES(?,?)",(k,json.dumps(v,ensure_ascii=False)))
        db.execute("INSERT OR IGNORE INTO settings VALUES('cursor','0')")
        db.execute("INSERT OR IGNORE INTO settings VALUES('last_search','0')")

def get_settings(db):
    return {r["key"]:json.loads(r["value"]) for r in db.execute("SELECT key,value FROM settings")}

def save_settings(db, incoming):
    out={}
    bounds={"interval":(90,3600),"timeout":(5,35),"pages":(1,25),"empty_pages":(1,5),"guard_port":(1024,65535),"validation_timeout":(5,30),"recheck_days":(1,365),"retry_hours":(1,168)}
    for k,(lo,hi) in bounds.items():
        v=incoming.get(k,DEFAULTS[k])
        if type(v) is not int or not lo<=v<=hi: raise ValueError(f"{k}: informe {lo}–{hi}")
        out[k]=v
    lang=incoming.get("language","all")
    if not isinstance(lang,str) or not re.fullmatch(r"(?:all|[a-z]{2,3}(?:-[A-Za-z]{2,4})?)",lang): raise ValueError("Idioma inválido")
    out["language"]=lang
    tr=incoming.get("time_range","")
    if tr not in ("","day","week","month","year"): raise ValueError("Janela temporal inválida")
    out["time_range"]=tr
    domains=incoming.get("domains",SEARCH_DOMAINS)
    if not isinstance(domains,list) or any(not isinstance(h,str) or h not in SEARCH_DOMAINS for h in domains): raise ValueError("Domínio não autorizado")
    out["domains"]=list(dict.fromkeys(domains))
    if not out["domains"]: raise ValueError("Selecione pelo menos um domínio")
    terms=incoming.get("terms","")
    if not isinstance(terms,str) or len(terms)>150 or any(part.startswith(("!",":","site:")) for part in terms.split()): raise ValueError("Termos complementares inválidos")
    out["terms"]=terms.strip()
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
        return urllib.parse.urlunsplit(("https",host,u.path or "/",u.query,u.fragment if host in ("mega.nz","mega.co.nz") else ""))
    except ValueError: return None

def normalize_thumbnail(value, media_url):
    """Only supplied HTTPS preview links on the same supported provider."""
    if not isinstance(value,str) or not value or len(value)>2048 or any(ord(c)<32 for c in value): return ""
    try:
        u=urllib.parse.urlsplit(value)
        media=urllib.parse.urlsplit(media_url)
        if (u.scheme!="https" or u.hostname not in HOSTS or HOSTS[u.hostname]!=HOSTS.get(media.hostname)
                or u.username or u.password or u.port not in (None,443) or not u.path or u.path=="/"):
            return ""
        return urllib.parse.urlunsplit(("https",u.hostname,u.path,u.query,""))
    except ValueError: return ""

def preview_url(row):
    """Return a link, never retrieve media bytes. Only render approved items."""
    if row["state"] not in ("approved","available","pending"): return ""
    url=row["url"]
    thumb=normalize_thumbnail(row["thumbnail_url"],url)
    if thumb: return thumb
    if row["kind"]=="image" and (re.search(IMAGE_EXT,urllib.parse.urlsplit(url).path,re.I)
                                  or (row["state"]=="available" and row["detail"].startswith("image/"))):
        return normalize_thumbnail(url,url)
    return ""

def search_domain_match(domain,host):
    return host==domain or (host=="www."+domain and HOSTS.get(host)==HOSTS.get(domain))

def classify(title,url):
    text=title+" "+urllib.parse.urlsplit(url).path
    if re.search(IMAGE_EXT,text,re.I): return "image"
    if re.search(VIDEO_EXT,text,re.I): return "video"
    if re.search(r"\b(?:video[s]?|v[ií]deo[s]?)\b",title,re.I): return "video"
    if MEDIA_WORDS.search(title): return "image"
    return None

def candidate_from_result(row,domain):
    """Keep only result metadata with explicit evidence of public publication."""
    if not isinstance(row,dict): return None
    url=normalize_url(row.get("url"))
    if not url or not search_domain_match(domain,urllib.parse.urlsplit(url).hostname): return None
    title=str(row.get("title") or "")[:300]
    snippet=str(row.get("content") or "")[:800]
    text=title+" "+snippet
    if BLOCK_SIGNAL.search(text) or not PUBLIC_SIGNAL.search(text): return None
    kind=classify(title,url)
    if not kind: return None
    return {"url":url,"title":title.strip() or "Mídia", "kind":kind,"provider":HOSTS[urllib.parse.urlsplit(url).hostname],"domain":domain,"thumbnail_url":normalize_thumbnail(row.get("thumbnail") or row.get("thumbnail_url"),url)}

def record_results(db,domain,rows):
    new=0; eligible=0; total=0
    for row in rows:
        if not isinstance(row,dict): continue
        url=normalize_url(row.get("url"))
        if not url or not search_domain_match(domain,urllib.parse.urlsplit(url).hostname): continue
        total+=1
        digest=hashlib.sha256(url.encode()).hexdigest()
        new+=db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)",(domain,digest)).rowcount
        c=candidate_from_result(row,domain)
        if c:
            eligible+=db.execute("INSERT OR IGNORE INTO media(url,domain,provider,title,kind,source,state,created,thumbnail_url) VALUES(?,?,?,?,?,'search','review',?,?)",(c["url"],domain,c["provider"],c["title"],c["kind"],time.time(),c["thumbnail_url"])).rowcount
            if c["thumbnail_url"]:
                db.execute("UPDATE media SET thumbnail_url=? WHERE url=? AND thumbnail_url=''",(c["thumbnail_url"],c["url"]))
    return {"matched":total,"new":new,"eligible":eligible}

def add_manual(db,url,title,kind,authorized,thumbnail=""):
    if authorized is not True: raise ValueError("Confirme que você possui autorização para acessar e catalogar a mídia.")
    url=normalize_url(url)
    if not url: raise ValueError("Link HTTPS inválido, provedor não suportado ou chave MEGA ausente.")
    if kind not in ("image","video"): raise ValueError("Selecione foto ou vídeo.")
    host=urllib.parse.urlsplit(url).hostname
    title=str(title or "").strip()[:300] or "Mídia"
    thumb=normalize_thumbnail(thumbnail,url)
    if thumbnail and not thumb: raise ValueError("Informe um link HTTPS de miniatura do mesmo provedor.")
    db.execute("INSERT INTO media(url,domain,provider,title,kind,source,state,created,thumbnail_url) VALUES(?,?,?,?,?,'manual','approved',?,?) ON CONFLICT(url) DO UPDATE SET state='approved',title=excluded.title,kind=excluded.kind,detail='',thumbnail_url=CASE WHEN excluded.thumbnail_url='' THEN media.thumbnail_url ELSE excluded.thumbnail_url END",(url,host,HOSTS[host],title,kind,time.time(),thumb))

def review(db,mid,approve,authorized=False):
    if approve and authorized is not True: raise ValueError("Confirme a autorização.")
    if approve:
        return db.execute("UPDATE media SET state='approved',detail='' WHERE id=? AND state='review'",(mid,)).rowcount
    return db.execute("DELETE FROM media WHERE id=?",(mid,)).rowcount

def guard_search(cfg,domain,page):
    params={"q":"site:"+domain+(" "+cfg["terms"] if cfg["terms"] else ""),"format":"json","categories":"general","language":cfg["language"],"pageno":str(page),"safesearch":"1"}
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
        conn.close()
        conn.request("GET","/search?"+urllib.parse.urlencode(params))
        resp=conn.getresponse()
        raw=resp.read(4_000_001)
        if resp.status!=200 or len(raw)>4_000_000: raise RuntimeError("Consulta rejeitada pelo Guard")
        data=json.loads(raw)
        if not isinstance(data.get("results"),list): raise RuntimeError("Resposta inválida")
        return data
    finally: conn.close()

def log(db,kind,msg):
    db.execute("INSERT INTO activity(ts,kind,message) VALUES(?,?,?)",(time.time(),kind,str(msg)[:350]))
    db.execute("DELETE FROM activity WHERE id NOT IN (SELECT id FROM activity ORDER BY id DESC LIMIT 500)")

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
        code=r.status; content=(r.getheader("Content-Type") or "").split(";")[0].lower()
        if code in (404,410): return "unavailable",f"HTTP {code}"
        if code in (401,403,429): return "pending",f"HTTP {code}; acesso não confirmado"
        if 200<=code<300:
            if content.startswith(("image/","video/")): return "available",content
            return "pending","Página acessível; tipo de mídia não confirmado"
        if 300<=code<400: return "pending","Redirecionamento; abra no provedor para verificar"
        return "pending",f"HTTP {code}; não confirmado"
    finally: c.close()

def validate_approved(db,mid,timeout):
    row=db.execute("SELECT * FROM media WHERE id=? AND state IN ('approved','available','pending')",(mid,)).fetchone()
    if not row: raise ValueError("Aprove uma mídia antes de validá-la.")
    try: state,detail=validate_link(row["url"],timeout)
    except (OSError,http.client.HTTPException,ValueError): state,detail="pending","Falha temporária na consulta de metadados"
    db.execute("UPDATE media SET state=?,checked=?,detail=? WHERE id=?",(state,time.time(),detail,mid))
    return {"state":state,"detail":detail}
