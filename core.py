"""Discovery and metadata catalogue. No downloads or automatic collection expansion."""
import hashlib
import http.client
import json
import re
import random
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
    "interval_min": 30, "interval_max": 40, "timeout": 35, "pages": 0, "empty_pages": 2,
    "language": "all", "time_range": "", "guard_port": 8890,
    "domains": SEARCH_DOMAINS.copy(), "terms": "",
    "validation_timeout": 20, "recheck_days": 7, "retry_hours": 24,
}
IMAGE_EXT = r"\.(?:jpg|jpeg|png|webp|gif|avif|bmp|tiff?)(?:$|[\s?#])"
NON_MEDIA_EXT = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|odt|ods|odp|rtf|txt|csv|tsv|epub|mobi|zip|rar|7z|tar|gz|bz2|xz|exe|msi|apk|iso|dmg|deb|rpm|mp3|wav|flac|aac|m4a|opus)$",re.I)
NON_MEDIA_TYPES={"application/pdf","application/msword","application/vnd.ms-excel","application/vnd.ms-powerpoint","application/rtf","text/rtf","text/csv","text/tab-separated-values","application/zip","application/x-zip-compressed","application/x-rar-compressed","application/vnd.rar","application/x-7z-compressed","application/x-tar","application/gzip","application/x-msdownload","application/vnd.android.package-archive","application/epub+zip"}
VIDEO_EXT = r"\.(?:mp4|m4v|webm|mov|mkv|avi|mpeg|mpg)(?:$|[\s?#])"
# Positive publication/rights signals. A search-index entry alone is not consent.
PUBLIC_SIGNAL = re.compile(r"\b(?:creative commons|cc[- ]by(?:[- ]sa)?|cc0|public domain|dom[ií]nio p[uú]blico|dominio publico|openly licensed|open access|official public|published for public|public gallery|galeria p[uú]blica|galer[ií]a p[uú]blica|public photo (?:album|collection)|public video collection|free to reuse|licensed media)\b", re.I)
MEDIA_WORDS = re.compile(r"\b(?:photo(?:s|graphy|graphs)?|image[s]?|foto[s]?|imagen(?:es)?|image[ns]?|imagens|picture[s]?|video[s]?|v[ií]deo[s]?|gallery|galeria)\b", re.I)
BLOCK_SIGNAL = re.compile(r"\b(?:private|confidential|leaked|nonconsensual|revenge porn|privad[oa]s?|confidencial|vazad[oa]s?|leak[s]?)\b", re.I)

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
        CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY,url TEXT NOT NULL UNIQUE,domain TEXT NOT NULL,provider TEXT NOT NULL,title TEXT NOT NULL,kind TEXT NOT NULL,source TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,checked REAL,detail TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY,ts REAL NOT NULL,kind TEXT NOT NULL,message TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS search_runs(id INTEGER PRIMARY KEY, phase TEXT NOT NULL, config TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS search_targets(run_id INTEGER NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE, domain TEXT NOT NULL, seq INTEGER NOT NULL, next_page INTEGER NOT NULL, collected INTEGER NOT NULL DEFAULT 0, empty INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,domain));
        CREATE TABLE IF NOT EXISTS search_pages(run_id INTEGER NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE, domain TEXT NOT NULL, page INTEGER NOT NULL, received REAL NOT NULL, payload TEXT, result_count INTEGER NOT NULL, warnings INTEGER NOT NULL, fingerprint TEXT NOT NULL DEFAULT '', processed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,domain,page));
        """)
        if "thumbnail_url" not in {r["name"] for r in db.execute("PRAGMA table_info(media)")}:
            db.execute("ALTER TABLE media ADD COLUMN thumbnail_url TEXT NOT NULL DEFAULT ''")
        if "warnings_json" not in {r["name"] for r in db.execute("PRAGMA table_info(activity)")}:
            db.execute("ALTER TABLE activity ADD COLUMN warnings_json TEXT NOT NULL DEFAULT '[]'")
        if first_durable_search:
            db.execute("UPDATE settings SET value='0' WHERE key='pages' AND value='10'")
        for k,v in DEFAULTS.items():
            db.execute("INSERT OR IGNORE INTO settings VALUES(?,?)",(k,json.dumps(v,ensure_ascii=False)))
        db.execute("INSERT OR IGNORE INTO settings VALUES('cursor','0')")
        db.execute("INSERT OR IGNORE INTO settings VALUES('last_search','0')")
        previous=get_settings(db)
        # Keep a possible in-flight cooldown from the earlier fixed-interval version.
        legacy_delay=previous.get("interval",0)
        legacy_deadline=previous.get("last_search",0)+legacy_delay if previous.get("last_search") else 0
        db.execute("INSERT OR IGNORE INTO settings VALUES('next_search_at',?)",(json.dumps(legacy_deadline),))
        db.execute("INSERT OR IGNORE INTO settings VALUES('search_delay',?)",(json.dumps(legacy_delay),))
        db.execute("DELETE FROM settings WHERE key='interval'")

def get_settings(db):
    return {r["key"]:json.loads(r["value"]) for r in db.execute("SELECT key,value FROM settings")}

def save_settings(db, incoming):
    out={}
    bounds={"interval_min":(15,3600),"interval_max":(15,3600),"timeout":(5,35),"pages":(0,25),"empty_pages":(1,5),"guard_port":(1024,65535),"validation_timeout":(5,30),"recheck_days":(1,365),"retry_hours":(1,168)}
    for k,(lo,hi) in bounds.items():
        v=incoming.get(k,DEFAULTS[k])
        if type(v) is not int or not lo<=v<=hi: raise ValueError(f"{k}: informe {lo}–{hi}")
        out[k]=v
    if out["interval_min"]>out["interval_max"]: raise ValueError("O intervalo mínimo não pode superar o máximo.")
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
    new=0; eligible=0; total=0; blocked=0; newly_blocked=0
    for row in rows:
        if not isinstance(row,dict): continue
        url=normalize_url(row.get("url"))
        if not url or not search_domain_match(domain,urllib.parse.urlsplit(url).hostname): continue
        total+=1
        if excluded_url(db,url):
            blocked+=1
            continue
        reason=non_media_extension(url)
        if reason:
            blocked+=1
            newly_blocked+=exclude_url(db,url,reason)
            continue
        digest=hashlib.sha256(url.encode()).hexdigest()
        new+=db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)",(domain,digest)).rowcount
        c=candidate_from_result(row,domain)
        if c:
            eligible+=db.execute("INSERT OR IGNORE INTO media(url,domain,provider,title,kind,source,state,created,thumbnail_url) VALUES(?,?,?,?,?,'search','review',?,?)",(c["url"],domain,c["provider"],c["title"],c["kind"],time.time(),c["thumbnail_url"])).rowcount
            if c["thumbnail_url"]:
                db.execute("UPDATE media SET thumbnail_url=? WHERE url=? AND thumbnail_url=''",(c["thumbnail_url"],c["url"]))
    return {"matched":total,"new":new,"eligible":eligible,"blocked":blocked,"newly_blocked":newly_blocked}

def add_manual(db,url,title,kind,authorized,thumbnail=""):
    if authorized is not True: raise ValueError("Confirme que você possui autorização para acessar e catalogar a mídia.")
    url=normalize_url(url)
    if not url: raise ValueError("Link HTTPS inválido, provedor não suportado ou chave MEGA ausente.")
    if excluded_url(db,url) or non_media_extension(url): raise ValueError("Link identificado como arquivo que não é foto ou vídeo.")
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
    domains=cfg["domains"]
    cursor=cfg.get("cursor",0)%len(domains)
    now=time.time()
    rid=db.execute("INSERT INTO search_runs(phase,config,created,updated) VALUES('collecting',?,?,?)",
                   (json.dumps(cfg),now,now)).lastrowid
    for seq,domain in enumerate(domains[cursor:]+domains[:cursor]):
        db.execute("INSERT OR IGNORE INTO checkpoints(domain) VALUES(?)",(domain,))
        row=db.execute("SELECT * FROM checkpoints WHERE domain=?",(domain,)).fetchone()
        page,empty=(1,0) if row["done"] else (row["page"],row["empty"])
        db.execute("INSERT INTO search_targets(run_id,domain,seq,next_page,empty) VALUES(?,?,?,?,?)",(rid,domain,seq,page,empty))
        db.execute("UPDATE checkpoints SET page=?,empty=?,done=0 WHERE domain=?",(page,empty,domain))
    log(db,"search",f"Rodada {rid}: coleta iniciada.")
    return active_search(db)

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
    urls=sorted({row["url"] for row in metadata if row.get("url")})
    fingerprint=hashlib.sha256(json.dumps(urls).encode()).hexdigest()
    repeated=db.execute("SELECT 1 FROM search_pages WHERE run_id=? AND domain=? AND fingerprint=? LIMIT 1",(rid,domain,fingerprint)).fetchone() is not None
    now=time.time()
    db.execute("INSERT INTO search_pages(run_id,domain,page,received,payload,result_count,warnings,fingerprint) VALUES(?,?,?,?,?,?,?,?)",
               (rid,domain,page,now,json.dumps(metadata,ensure_ascii=False),len(rows),len(failures),fingerprint))
    empty=target["empty"]+1 if not urls or repeated else 0
    exhausted=empty>=cfg["empty_pages"]
    collected=target["collected"]+1
    done=exhausted or (cfg["pages"]>0 and collected>=cfg["pages"])
    db.execute("UPDATE search_targets SET next_page=?,collected=?,empty=?,done=? WHERE run_id=? AND domain=?",
               (page+1,collected,empty,int(done),rid,domain))
    db.execute("UPDATE checkpoints SET page=?,empty=?,done=?,checked=? WHERE domain=?",
               (page+1,empty,int(exhausted),now,domain))
    db.execute("UPDATE search_runs SET updated=? WHERE id=?",(now,rid))
    warning_count=f" · {len(failures)} aviso"+("s" if len(failures)!=1 else "") if failures else ""
    log(db,"search",f"{domain} · página {page}: {len(rows)} resultados salvos{warning_count}.",warnings=failures)

def process_search_page(db,rid):
    """Commit catalog changes and completion marker together; replay after rollback is safe."""
    if db.execute("SELECT phase FROM search_runs WHERE id=?",(rid,)).fetchone()["phase"]!="processing":
        raise ValueError("Coleta ainda não concluída.")
    row=db.execute("SELECT p.* FROM search_pages p JOIN search_targets t ON t.run_id=p.run_id AND t.domain=p.domain WHERE p.run_id=? AND p.processed=0 ORDER BY t.seq,p.page LIMIT 1",(rid,)).fetchone()
    if not row: return False
    counts=record_results(db,row["domain"],json.loads(row["payload"]))
    db.execute("UPDATE search_pages SET processed=1,payload=NULL WHERE run_id=? AND domain=? AND page=?",(rid,row["domain"],row["page"]))
    db.execute("UPDATE search_runs SET updated=? WHERE id=?",(time.time(),rid))
    blocked=f", {counts['blocked']} ignorados pela lista negra ({counts['newly_blocked']} novos)" if counts["blocked"] else ""
    log(db,"search",f"{row['domain']} · página {row['page']}: {counts['new']} novos links, {counts['eligible']} candidatos elegíveis{blocked}.")
    return True

def search_history(db):
    return [dict(r) for r in db.execute("""SELECT r.id,r.phase,r.created,r.updated,
        (SELECT count(*) FROM search_pages p WHERE p.run_id=r.id) AS pages,
        (SELECT coalesce(sum(result_count),0) FROM search_pages p WHERE p.run_id=r.id) AS results,
        (SELECT count(*) FROM search_pages p WHERE p.run_id=r.id AND p.processed=1) AS processed,
        (SELECT count(*) FROM search_targets t WHERE t.run_id=r.id AND t.done=1) AS domains_done,
        (SELECT count(*) FROM search_targets t WHERE t.run_id=r.id) AS domains_total
        FROM search_runs r ORDER BY r.id DESC LIMIT 10""")]

def finish_search(db,rid):
    db.execute("UPDATE search_runs SET phase='complete',updated=? WHERE id=?",(time.time(),rid))
    db.execute("DELETE FROM search_runs WHERE phase='complete' AND id NOT IN (SELECT id FROM search_runs WHERE phase='complete' ORDER BY id DESC LIMIT 10)")
    log(db,"search","Rodada manual concluída.")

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

def engine_warnings(value):
    """Normalize SearXNG/Guard engine warnings without guessing unknown reasons."""
    translated={
        "access denied":"Acesso negado", "too many requests":"Limite de requisições",
        "too many request":"Limite de requisições", "timeout":"Tempo limite excedido",
        "captcha":"CAPTCHA", "parsing error":"Erro ao interpretar resposta",
        "unexpected crash":"Falha interna do buscador", "http error":"Erro HTTP",
        "ssl error: certificate validation has failed":"Certificado SSL inválido",
        "busy":"Ocupado", "unavailable":"Indisponível",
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
            if non_media_type(content): return "nonmedia",content
            return "pending","Página acessível; tipo de mídia não confirmado"
        if 300<=code<400: return "pending","Redirecionamento; abra no provedor para verificar"
        return "pending",f"HTTP {code}; não confirmado"
    finally: c.close()

def validate_approved(db,mid,timeout):
    row=db.execute("SELECT * FROM media WHERE id=? AND state IN ('approved','available','pending')",(mid,)).fetchone()
    if not row: raise ValueError("Aprove uma mídia antes de validá-la.")
    banned=excluded_url(db,row["url"])
    reason=banned["reason"] if banned else non_media_extension(row["url"])
    if reason:
        state,detail="nonmedia",reason
    else:
        try: state,detail=validate_link(row["url"],timeout)
        except (OSError,http.client.HTTPException,ValueError): state,detail="pending","Falha temporária na consulta de metadados"
    if state=="nonmedia":
        exclude_url(db,row["url"],detail)
        detail="Lista negra: "+detail
    elif state=="available":
        # HEAD confirms the actual type rather than trusting the initial title.
        kind="image" if detail.startswith("image/") else "video"
        db.execute("UPDATE media SET kind=? WHERE id=?",(kind,mid))
    db.execute("UPDATE media SET state=?,checked=?,detail=? WHERE id=?",(state,time.time(),detail,mid))
    return {"state":state,"detail":detail}
