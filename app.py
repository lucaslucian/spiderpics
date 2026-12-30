#!/usr/bin/env python3
"""SpiderPics manual dashboard."""
import argparse
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from http.cookies import SimpleCookie
import core

ROOT=Path(__file__).resolve().parent
STATE=Path(os.getenv("SPIDERPICS_STATE","/var/lib/spiderpics"))
DB=STATE/"catalog.sqlite3"
AUTH=STATE/"auth.json"
def parse_bind_addresses(value):
    """Accept only explicit private, loopback or shared-address IPv4 listeners."""
    allowed=tuple(ipaddress.IPv4Network(n) for n in ("127.0.0.0/8","10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","100.64.0.0/10"))
    addresses=[]
    for raw in value.split(","):
        try: ip=ipaddress.IPv4Address(raw.strip())
        except ipaddress.AddressValueError as e: raise ValueError("Informe endereços IPv4 privados separados por vírgula.") from e
        if not any(ip in net for net in allowed):
            raise ValueError("Somente endereços locais ou privados específicos são permitidos.")
        if str(ip) not in addresses: addresses.append(str(ip))
    if not addresses: raise ValueError("Informe pelo menos um endereço.")
    return tuple(addresses)

BIND=os.getenv("SPIDERPICS_BIND","127.0.0.1")
BIND_IPS=parse_bind_addresses(BIND)
PORT=int(os.getenv("SPIDERPICS_PORT","3006"))
STOP=threading.Event()
JOB_LOCK=threading.Lock()
SESSION_LOCK=threading.Lock()
SESSIONS={}
ATTEMPTS={}
JOB={"running":False,"domain":None,"page":None,"message":"Nenhuma busca iniciada."}
VALIDATION_LOCK=threading.Lock()

def initialize_auth():
    STATE.mkdir(parents=True,exist_ok=True)
    if AUTH.exists():
        print("Credenciais existentes preservadas."); return
    password=getpass.getpass("Defina a senha do administrador (mínimo 12 caracteres): ")
    if len(password)<12 or password!=getpass.getpass("Confirme: "):
        raise SystemExit("Senha inválida ou não coincide.")
    salt=secrets.token_bytes(24)
    digest=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600_000)
    fd=os.open(AUTH,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w") as f:
        json.dump({"salt":salt.hex(),"hash":digest.hex()},f)

def password_ok(password):
    if not isinstance(password,str) or not 1<=len(password)<=256: return False
    data=json.loads(AUTH.read_text())
    digest=hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(data["salt"]),600_000)
    return hmac.compare_digest(digest.hex(),data["hash"])

def set_job(**kw):
    with JOB_LOCK: JOB.update(kw)

def save_key(db,key,value):
    db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,json.dumps(value)))

def log_activity(kind,message):
    with core.db_open(DB) as db: core.log(db,kind,message)

def run_discovery():
    try:
        with core.db_open(DB) as db:
            cfg=core.get_settings(db)
            domains=cfg["domains"]
            cursor=cfg.get("cursor",0)%len(domains)
            core.log(db,"search","Operação manual iniciada.")
        for i in range(len(domains)):
            if STOP.is_set(): break
            idx=(cursor+i)%len(domains)
            domain=domains[idx]
            with core.db_open(DB) as db:
                db.execute("INSERT OR IGNORE INTO checkpoints(domain) VALUES(?)",(domain,))
                row=db.execute("SELECT * FROM checkpoints WHERE domain=?",(domain,)).fetchone()
                page,empty=(1,0) if row["done"] else (row["page"],row["empty"])
                db.execute("UPDATE checkpoints SET page=?,empty=?,done=0 WHERE domain=?",(page,empty,domain))
                save_key(db,"cursor",idx)
                core.log(db,"search",f"{domain}: retomando na página {page}.")
            for _ in range(cfg["pages"]):
                if STOP.is_set(): break
                with core.db_open(DB) as db:
                    last=core.get_settings(db).get("last_search",0)
                wait=max(0,last+cfg["interval"]-time.time())
                set_job(domain=domain,page=page,message=f"Aguardando intervalo de {wait:.0f}s." if wait else "Consultando Guard.")
                if wait:
                    log_activity("search",f"{domain} · página {page}: aguardando {wait:.0f}s para consultar.")
                if STOP.wait(wait): break
                set_job(message="Consultando Guard.")
                log_activity("search",f"{domain} · página {page}: consultando SearXNG Guard.")
                try:
                    data=core.guard_search(cfg,domain,page)
                except Exception:
                    with core.db_open(DB) as db:
                        save_key(db,"last_search",time.time())
                        core.log(db,"warning",f"{domain} · página {page}: Guard indisponível; operação interrompida.")
                    set_job(message="Guard indisponível. Verifique e continue manualmente.")
                    return
                with core.db_open(DB) as db:
                    save_key(db,"last_search",time.time())
                    rows=data["results"]
                    failures=data.get("unresponsive_engines",[])
                    if not rows and failures:
                        core.log(db,"warning",f"{domain} · página {page}: mecanismos indisponíveis; posição preservada.")
                        set_job(message="Mecanismos indisponíveis. Aguarde a recuperação e continue manualmente.")
                        return
                    counts=core.record_results(db,domain,rows)
                    empty=0 if counts["new"] else empty+1
                    done=int(empty>=cfg["empty_pages"] or not rows)
                    core.log(db,"search",f"{domain} · página {page}: {len(rows)} resultados, {counts['new']} novos links, {counts['eligible']} candidatos elegíveis, {len(failures)} avisos.")
                    db.execute("UPDATE checkpoints SET page=?,empty=?,done=?,checked=? WHERE domain=?",(page+1,empty,done,time.time(),domain))
                    page+=1
                    if done: break
            if STOP.is_set(): break
            with core.db_open(DB) as db: save_key(db,"cursor",(idx+1)%len(domains))
        message="Busca pausada." if STOP.is_set() else "Rodada manual concluída."
        log_activity("search",message)
        set_job(message=message)
    except Exception:
        with core.db_open(DB) as db: core.log(db,"warning","Falha na operação manual; posição registrada até a última página concluída.")
        set_job(message="Falha na operação. Consulte os registros.")
    finally:
        set_job(running=False)

def start_discovery():
    with JOB_LOCK:
        if JOB["running"]: raise ValueError("Já existe uma busca em execução.")
        STOP.clear()
        JOB.update(running=True,message="Preparando consulta.")
        threading.Thread(target=run_discovery,daemon=True).start()

def snapshot():
    with core.db_open(DB) as db:
        counts={r["state"]:r["n"] for r in db.execute("SELECT state,count(*) AS n FROM media GROUP BY state")}
        media_types={r["kind"]:r["n"] for r in db.execute("SELECT kind,count(*) AS n FROM media WHERE state IN ('approved','available','pending') GROUP BY kind")}
        checkpoints=[dict(r) for r in db.execute("SELECT * FROM checkpoints ORDER BY domain")]
        events=[dict(r) for r in db.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 20")]
        providers=[dict(r) for r in db.execute("SELECT provider,count(*) AS n FROM media WHERE state IN ('approved','available','pending') GROUP BY provider ORDER BY n DESC")]
    with JOB_LOCK: job=dict(JOB)
    return {"job":job,"counts":counts,"types":media_types,"checkpoints":checkpoints,"events":events,"providers":providers}

def session_id(handler):
    cookie=SimpleCookie()
    try: cookie.load(handler.headers.get("Cookie",""))
    except Exception: return None
    token=cookie.get("spiderpics_session")
    if not token: return None
    with SESSION_LOCK:
        expiry=SESSIONS.get(token.value,0)
        return token.value if expiry>time.time() else None

def login(handler,password):
    now=time.time(); ip=handler.client_address[0]
    with SESSION_LOCK:
        for key,values in list(ATTEMPTS.items()):
            remaining=[t for t in values if now-t<900]
            if remaining: ATTEMPTS[key]=remaining
            else: ATTEMPTS.pop(key,None)
        if len(ATTEMPTS.get(ip,[]))>=5 or sum(map(len,ATTEMPTS.values()))>=20: return 429,None
        ATTEMPTS.setdefault(ip,[]).append(now)
    if not password_ok(password): return 401,None
    token=secrets.token_urlsafe(32)
    with SESSION_LOCK:
        ATTEMPTS.pop(ip,None)
        for t,expiry in list(SESSIONS.items()):
            if expiry<=now: SESSIONS.pop(t,None)
        SESSIONS[token]=now+43200
    return 200,token

class Handler(BaseHTTPRequestHandler):
    server_version="SpiderPics"
    def log_message(self,*a): pass
    def response(self,code,body,ctype="application/json; charset=utf-8",cookie=None):
        if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Frame-Options","DENY")
        image_sources=" ".join("https://"+host for host in sorted(core.HOSTS))
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' "+image_sources+"; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        if cookie: self.send_header("Set-Cookie",cookie)
        self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError): pass
    def valid_host(self):
        host=self.headers.get("Host","")
        allowed={f"{address}:{PORT}" for address in BIND_IPS}
        if "127.0.0.1" in BIND_IPS: allowed.add(f"localhost:{PORT}")
        return host in allowed
    def verify_request(self):
        if not self.valid_host(): self.response(400,{"error":"Host inválido"}); return False
        if self.command=="POST":
            origin=self.headers.get("Origin")
            if origin and origin != "http://"+self.headers.get("Host",""):
                self.response(403,{"error":"Origem inválida"}); return False
        return True
    def do_GET(self):
        if not self.verify_request(): return
        route=urllib.parse.urlsplit(self.path)
        if route.path in ("/","/app.js","/style.css"):
            files={"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8")}
            name,ctype=files[route.path]
            self.response(200,(ROOT/"static"/name).read_bytes(),ctype); return
        if route.path=="/healthz": self.response(200,{"ok":True,"manual_only":True}); return
        if not session_id(self): self.response(401,{"error":"Entre para acessar."}); return
        try:
            if route.path=="/api/status": self.response(200,snapshot())
            elif route.path=="/api/settings":
                with core.db_open(DB) as db: cfg=core.get_settings(db)
                cfg={k:cfg[k] for k in core.DEFAULTS}
                self.response(200,{"settings":cfg,"providers":core.PROVIDERS})
            elif route.path=="/api/media":
                p=dict(urllib.parse.parse_qsl(route.query,max_num_fields=10))
                view=p.get("view","catalog"); page=max(1,min(100000,int(p.get("page",1))))
                if view not in ("catalog","review","unavailable"): raise ValueError("Filtro inválido")
                state={"catalog":"('approved','available','pending')","review":"('review')","unavailable":"('unavailable')"}[view]
                term=p.get("q","")[:100]
                kind=p.get("kind","")
                if kind not in ("","image","video"): raise ValueError("Tipo inválido")
                with core.db_open(DB) as db:
                    where=f"state IN {state} AND (title LIKE ? OR provider LIKE ?)"+(" AND kind=?" if kind else "")
                    args=("%"+term+"%","%"+term+"%")+((kind,) if kind else ())
                    total=db.execute("SELECT count(*) FROM media WHERE "+where,args).fetchone()[0]
                    items=[dict(r) for r in db.execute("SELECT * FROM media WHERE "+where+" ORDER BY id DESC LIMIT 30 OFFSET ?",args+((page-1)*30,))]
                # Review records expose only metadata, not raw links, until authorization.
                for item in items:
                    item["preview_url"]=core.preview_url(item)
                    item.pop("thumbnail_url",None)
                    if view=="review": item.pop("url",None)
                self.response(200,{"items":items,"total":total,"page":page})
            else: self.response(404,{"error":"Página não encontrada"})
        except (ValueError,sqlite_error()): self.response(400,{"error":"Consulta inválida"})
    def do_POST(self):
        if not self.verify_request(): return
        path=urllib.parse.urlsplit(self.path).path
        try:
            size=int(self.headers.get("Content-Length","0"))
            if size<0 or size>16384 or self.headers.get("Content-Type","").split(";")[0]!="application/json":
                raise ValueError("Formato inválido")
            body=json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body,dict): raise ValueError("Formato inválido")
            if path=="/api/login":
                code,token=login(self,body.get("password"))
                self.response(code,{"ok":code==200,"error":"" if code==200 else "Senha inválida ou limite de tentativas."},cookie=f"spiderpics_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=43200" if token else None); return
            sid=session_id(self)
            if not sid: self.response(401,{"error":"Entre para acessar."}); return
            if path=="/api/logout":
                with SESSION_LOCK: SESSIONS.pop(sid,None)
                self.response(200,{"ok":True},cookie="spiderpics_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"); return
            if path=="/api/start": start_discovery()
            elif path=="/api/pause":
                STOP.set()
                log_activity("search","Pausa solicitada.")
            elif path=="/api/settings":
                with JOB_LOCK:
                    if JOB["running"]: raise ValueError("Pause a busca antes de alterar as configurações.")
                    with core.db_open(DB) as db:
                        core.save_settings(db,body)
                        core.log(db,"settings","Configurações atualizadas.")
            elif path=="/api/reset":
                with JOB_LOCK:
                    if JOB["running"]: raise ValueError("Pause a busca antes de redefinir a posição.")
                    with core.db_open(DB) as db:
                        db.execute("DELETE FROM checkpoints"); save_key(db,"cursor",0)
                        core.log(db,"search","Posição da fila redefinida manualmente; catálogo e duplicatas preservados.")
            elif path=="/api/add":
                with core.db_open(DB) as db:
                    core.add_manual(db,body.get("url"),body.get("title"),body.get("kind"),body.get("authorized"),body.get("thumbnail_url",""))
                    core.log(db,"catalog","Link adicionado manualmente.")
            elif path=="/api/review":
                with core.db_open(DB) as db:
                    approved=body.get("approve") is True
                    if core.review(db,int(body["id"]),approved,body.get("authorized")):
                        core.log(db,"catalog","Mídia aprovada." if approved else "Mídia removida.")
            elif path=="/api/validate":
                if not VALIDATION_LOCK.acquire(blocking=False): raise ValueError("Já existe uma verificação manual em andamento.")
                try:
                    with core.db_open(DB) as db:
                        mid=int(body["id"])
                        cfg=core.get_settings(db)
                        row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
                        if not row or row["state"] not in ("approved","available","pending"): raise ValueError("Mídia não aprovada.")
                        if row["checked"]:
                            wait=cfg["recheck_days"]*86400 if row["state"]=="available" else cfg["retry_hours"]*3600
                            if time.time()-row["checked"]<wait: raise ValueError("Ainda não chegou o prazo de nova verificação.")
                        result=core.validate_approved(db,mid,cfg["validation_timeout"])
                        core.log(db,"catalog","Validação manual: "+result["detail"])
                    self.response(200,result); return
                finally: VALIDATION_LOCK.release()
            else: self.response(404,{"error":"Ação não encontrada"}); return
            self.response(200,{"ok":True})
        except (ValueError,KeyError,TypeError) as e: self.response(400,{"error":str(e)[:180]})
        except sqlite_error(): self.response(503,{"error":"Banco ocupado. Tente novamente."})

def sqlite_error():
    import sqlite3
    return sqlite3.Error

def serve_interfaces(addresses,port):
    """Bind each address separately; unavailable interfaces never block healthy ones."""
    listeners={}
    reported={}
    while True:
        for address in addresses:
            if address in listeners:
                server,worker=listeners[address]
                if worker.is_alive(): continue
                server.server_close()
                del listeners[address]
            try:
                server=ThreadingHTTPServer((address,port),Handler)
            except OSError as exc:
                message=str(exc)
                if reported.get(address)!=message:
                    print(f"Interface {address}:{port} indisponível; nova tentativa em 10s ({message}).",flush=True)
                    reported[address]=message
                continue
            worker=threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            listeners[address]=(server,worker)
            reported.pop(address,None)
            print(f"SpiderPics em http://{address}:{port}; operações manuais.",flush=True)
        time.sleep(10)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("command",nargs="?",default="serve",choices=["serve","init-auth","reset-auth"])
    cmd=parser.parse_args().command
    if cmd=="reset-auth":
        if not AUTH.exists(): raise SystemExit("Execute init-auth.")
        if input("Digite RESET para substituir a senha: ")!="RESET": return
        backup=AUTH.with_suffix(".bak")
        AUTH.replace(backup)
        try: initialize_auth()
        except BaseException:
            if not AUTH.exists(): backup.replace(AUTH)
            raise
        backup.unlink(missing_ok=True)
        return
    if cmd=="init-auth": initialize_auth(); return
    STATE.mkdir(parents=True,exist_ok=True)
    if not AUTH.exists(): raise SystemExit("Configure a senha antes de iniciar.")
    core.initialize(DB)
    log_activity("system","Serviço iniciado. Aguardando operação manual.")
    serve_interfaces(BIND_IPS,PORT)

if __name__=="__main__": main()
