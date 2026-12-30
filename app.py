#!/usr/bin/env python3
"""SpiderPics dashboard."""
import argparse
import getpass
import hashlib
import hmac
import http.client
import re
import socket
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
VIEWER_SOCKET=Path("/var/lib/spiderpics-viewer/viewer.sock")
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
STREAM_LOCK=threading.Lock()
STREAM_PROVIDERS=set()
VALIDATION_JOB_LOCK=threading.Lock()
VALIDATION_STOP=threading.Event()
VALIDATION_JOB={"running":False,"provider":None,"checked":0,"message":"Nenhuma verificação iniciada.","wait_until":0}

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
            run=core.begin_search(db)
            rid,phase=run["id"],run["phase"]
            cfg=json.loads(run["config"])
        # Finish old durable pages once, then start the new prefix round on this manual click.
        while phase=="processing" and ("search_prefixes" not in cfg or "batch_pages" not in cfg) and not STOP.is_set():
            set_job(domain=None,page=None,message="Tratando páginas restantes da rodada anterior.")
            with core.db_open(DB) as db:
                if core.process_search_page(db,rid): continue
                core.finish_search(db,rid)
                run=core.begin_search(db)
                rid,phase=run["id"],run["phase"]
                cfg=json.loads(run["config"])
        while phase=="collecting" and not STOP.is_set():
            # Recover and treat committed pages before fetching another page.
            while not STOP.is_set():
                with core.db_open(DB) as db:
                    if not core.process_search_page(db,rid): break
                set_job(message="Página salva tratada; candidatos liberados.")
            if STOP.is_set(): break
            with core.db_open(DB) as db:
                target=core.next_search_target(db,rid,cfg)
                retry_at=core.pending_search_retry(db,rid) if target is None else None
                if target is None and retry_at is None:
                    db.execute("UPDATE search_runs SET phase='processing',updated=? WHERE id=?",(time.time(),rid))
                    core.log(db,"search",f"Rodada {rid}: coleta completa. Finalizando tratamento local.")
                    phase="processing"
                    break
                deadline,previous_delay=core.search_cooldown(db)
            if target is None:
                until=max(retry_at,deadline)
                wait=max(0,until-time.time())
                set_job(domain=None,page=None,wait_until=until,wait_delay=0,wait_reason="Consultas adiadas",message="Consultas adiadas.")
                if wait: log_activity("search",f"Consultas restantes adiadas; próxima tentativa em {wait:.0f}s.")
                if STOP.wait(wait): break
                continue
            domain,page=target["domain"],target["next_page"]
            wait=max(0,deadline-time.time())
            set_job(domain=domain,page=page,wait_until=deadline if wait else 0,wait_delay=previous_delay,wait_reason="",message="Aguardando intervalo." if wait else "Consultando Guard.")
            if wait: log_activity("search",f"{domain} · página {page}: aguardando {wait:.0f}s (intervalo sorteado: {previous_delay}s).")
            if STOP.wait(wait): break
            set_job(message="Consultando Guard.",wait_until=0)
            # Persist the attempt before network I/O to preserve the minimum cooldown after a crash.
            with core.db_open(DB) as db:
                delay=core.begin_search_attempt(db,cfg["timeout"])
                core.log(db,"search",f"{domain} · página {page}: consultando SearXNG Guard. Próximo intervalo: {delay}s.")
            try:
                data=core.guard_search(dict(cfg,_retry_available_engines=True) if target["failures"] else cfg,domain,page)
            except Exception:
                with core.db_open(DB) as db:
                    core.finish_search_attempt(db,delay)
                    until=core.defer_search_target(db,rid,target,"Guard indisponível")
                    # A transport failure may affect every target. Preserve a minimum global pause.
                    core.save_search_timing(db,max(delay,60),time.time())
                    core.record_engine_stats(db,rid,domain,{"results":[],"unresponsive_engines":[["guard","unavailable"]]})
                    retry_text="retomada no próximo ciclo" if until is None else f"adiada por {max(0,until-time.time()):.0f}s"
                    core.log(db,"warning",f"{domain} · página {page}: Guard indisponível; {retry_text}. Continuando outras consultas.")
                continue
            # Commit each response before local treatment on the next iteration.
            with core.db_open(DB) as db:
                core.finish_search_attempt(db,delay)
                if data.get("guard_hold_until"):
                    for item in db.execute("SELECT * FROM search_targets WHERE run_id=? AND done=0",(rid,)).fetchall():
                        core.postpone_target(db,rid,item,"Suspensão global do Guard",time.time())
                    core.record_engine_stats(db,rid,domain,data)
                    core.log(db,"warning","Guard em suspensão global: consultas restantes preservadas para o próximo ciclo.",warnings=core.engine_warnings(data.get("unresponsive_engines")))
                    continue
                if not data["results"] and data.get("unresponsive_engines"):
                    until=core.defer_search_target(db,rid,target,"Resposta inconclusiva dos buscadores")
                    core.record_engine_stats(db,rid,domain,data)
                    retry_text="retomada no próximo ciclo" if until is None else f"adiada por {max(0,until-time.time()):.0f}s"
                    core.log(db,"warning",f"{domain} · página {page}: resposta inconclusiva; {retry_text}. Continuando outras consultas.",warnings=core.engine_warnings(data.get("unresponsive_engines")))
                    continue
                core.save_search_page(db,rid,target,data,cfg)
        if phase=="processing" and not STOP.is_set():
            set_job(domain=None,page=None,message="Tratando páginas salvas localmente.")
            while not STOP.is_set():
                with core.db_open(DB) as db:
                    if not core.process_search_page(db,rid):
                        core.finish_search(db,rid)
                        deferred=db.execute("SELECT count(*) FROM search_targets WHERE run_id=? AND deferred=1",(rid,)).fetchone()[0]
                        set_job(message=f"Rodada concluída · {deferred} consultas para o próximo ciclo." if deferred else "Rodada concluída.")
                        return
        log_activity("search","Busca pausada; páginas salvas preservadas.")
        set_job(message="Pausada. Retomada manual ou na próxima execução agendada.")
    except Exception:
        log_activity("warning","Falha na operação; páginas e posição já gravadas preservadas.")
        set_job(message="Falha na operação. Consulte os registros.")
    finally:
        set_job(running=False,wait_until=0)

def recover_search():
    with core.db_open(DB) as db:
        pending=core.active_search(db)
        if pending:
            log= "Tratamento pendente" if pending["phase"]=="processing" else "Coleta pendente"
            core.log(db,"system",f"Rodada {pending['id']} recuperada. {log}; aguardando retomada manual ou agendada.")
            set_job(running=False,domain=None,page=None,message=log+". Retomada manual ou agendada.")
        else:
            core.log(db,"system","Serviço iniciado. Aguardando operação manual ou agendada.")

def start_discovery(automatic=False,now=None):
    now=time.time() if now is None else now
    with JOB_LOCK:
        with core.db_open(DB) as db:
            cfg=core.get_settings(db)
            if automatic and (not cfg["auto_search"] or cfg["next_auto_at"]>now): return False
            if JOB["running"]:
                if not automatic: raise ValueError("Já existe uma busca em execução.")
                save_key(db,"next_auto_at",now+cfg["auto_hours"]*3600)
                core.log(db,"search","Agendamento: busca já em execução; próximo ciclo agendado sem duplicar workers.")
                return False
            save_key(db,"next_auto_at",now+cfg["auto_hours"]*3600)
            if automatic: core.log(db,"search","Agendamento: iniciando busca e verificação.")
        STOP.clear()
        JOB.update(running=True,message="Preparando consulta.",wait_until=0,wait_reason="")
        threading.Thread(target=run_discovery,daemon=True).start()
        return True

def start_cycle(automatic=False,now=None):
    if not start_discovery(automatic,now): return False
    with VALIDATION_JOB_LOCK: validation_running=VALIDATION_JOB["running"]
    if not validation_running:
        try: start_validation()
        except ValueError: log_activity("validation","Verificação individual em andamento; inicie o worker após a conclusão.")
    return True

def scheduler_loop():
    while True:
        try: start_cycle(automatic=True)
        except Exception as exc:
            try: log_activity("warning",f"Falha no agendamento ({type(exc).__name__}); nova checagem em 30s.")
            except sqlite_error(): pass
        time.sleep(30)

def set_validation_job(**values):
    with VALIDATION_JOB_LOCK: VALIDATION_JOB.update(values)

def validate_one(mid,allow_candidate=False):
    """Caller serializes the verification worker and manual single-item requests."""
    with core.db_open(DB) as db:
        cfg=core.get_settings(db)
        row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
        if not row or row["state"] not in (("awaiting","approved","available","pending") if allow_candidate else ("approved","available","pending")): raise ValueError("Mídia não elegível para verificação.")
        now=time.time()
        if row["checked"] is not None:
            wait=cfg["recheck_days"]*86400 if row["state"]=="available" else cfg["retry_hours"]*3600
            if now-row["checked"]<wait: raise ValueError("Ainda não chegou o prazo de nova verificação.")
        block=core.validation_block(db,row["provider"],now)
        if block:
            raise ValueError(f"{row['provider']} suspenso até {time.strftime('%Y-%m-%d %H:%M:%SZ',time.gmtime(block['until']))}.")
        deadline,_=core.validation_deadline(db)
        if deadline>now: raise ValueError(f"Aguarde {int(deadline-now)+1}s para a próxima verificação.")
        delay=core.begin_validation_attempt(db,cfg)
        provider=row["provider"]
        stage="candidato antes da revisão" if row["state"]=="awaiting" else "link aprovado"
        core.log(db,"validation",f"{provider} · item #{mid}: consultando {stage}. Próximo intervalo: {delay}s.")
    with core.db_open(DB) as db:
        result=core.validate_approved(db,mid,cfg["validation_timeout"])
        core.validation_timing(db,delay,time.time()+delay)
        core.record_validation_block(db,provider,result,cfg)
        labels={"review":"Enviado para Revisar","removed":"Removido","awaiting":"Aguardando nova tentativa","pending":"Pendente","available":"Disponível","nonmedia":"Lista negra","candidate_folder":"Pasta ignorada"}
        core.log(db,"validation",f"{provider} · item #{mid} · {labels.get(result['state'],result['state'])}: {result['detail']}")
    return result

def run_validation():
    try:
        log_activity("validation","Worker de verificação iniciado.")
        last_wait=None
        while not VALIDATION_STOP.is_set():
            with core.db_open(DB) as db:
                cfg=core.get_settings(db)
                item=core.next_validation_item(db,cfg)
                deadline,delay=core.validation_deadline(db)
                queue=core.validation_queue(db,cfg) if not item else None
            if not item:
                with JOB_LOCK: searching=JOB["running"]
                reason=f"{queue['total']} na fila · {queue['triage']} em triagem · {queue['suspended']} suspensos · {queue['retry']} aguardando nova tentativa."
                if searching:
                    message="Aguardando candidatos das próximas páginas. "+reason
                    set_validation_job(provider=None,wait_until=0,message=message)
                    if message!=last_wait: log_activity("validation",message)
                    last_wait=message
                    if VALIDATION_STOP.wait(5): break
                    continue
                message="Rodada concluída: nenhum item liberado. "+reason
                set_validation_job(provider=None,message=message)
                log_activity("validation",message)
                return
            last_wait=None
            wait=max(0,deadline-time.time())
            if wait:
                set_validation_job(provider=item["provider"],wait_until=deadline,wait_delay=delay,message="Aguardando intervalo.")
                log_activity("validation",f"{item['provider']} · item #{item['id']}: aguardando {wait:.0f}s (intervalo sorteado: {delay}s).")
                if VALIDATION_STOP.wait(wait): break
            if VALIDATION_STOP.is_set(): break
            with VALIDATION_LOCK:
                if VALIDATION_STOP.is_set(): break
                set_validation_job(provider=item["provider"],wait_until=0,message="Consultando metadados.")
                try: validate_one(item["id"],allow_candidate=True)
                except ValueError as exc:
                    log_activity("validation",f"Item #{item['id']} adiado: {exc}")
                    continue
                with VALIDATION_JOB_LOCK: VALIDATION_JOB["checked"]+=1
        set_validation_job(provider=None,message="Verificação pausada.")
        log_activity("validation","Worker de verificação pausado.")
    except Exception as exc:
        set_validation_job(provider=None,message="Falha na verificação. Consulte os registros.")
        log_activity("validation",f"Worker de verificação interrompido ({type(exc).__name__}); posição e esperas preservadas.")
    finally:
        set_validation_job(running=False,wait_until=0)

def start_validation():
    with VALIDATION_JOB_LOCK:
        if VALIDATION_JOB["running"]: raise ValueError("Worker de verificação já está em execução.")
        if VALIDATION_LOCK.locked(): raise ValueError("Aguarde a verificação individual atual.")
        VALIDATION_STOP.clear()
        VALIDATION_JOB.update(running=True,provider=None,checked=0,message="Preparando verificação.",wait_until=0)
        threading.Thread(target=run_validation,daemon=True).start()

def snapshot():
    with core.db_open(DB) as db:
        counts={r["state"]:r["n"] for r in db.execute("SELECT state,count(*) AS n FROM media GROUP BY state")}
        media_types={r["kind"]:r["n"] for r in db.execute("SELECT kind,count(*) AS n FROM media WHERE state IN ('approved','available','pending') GROUP BY kind")}
        active=core.active_search(db)
        cfg=core.get_settings(db)
        targets=set(core.search_targets(cfg))
        if active: targets.update(r["domain"] for r in db.execute("SELECT domain FROM search_targets WHERE run_id=?",(active["id"],)))
        checkpoints=[dict(r) for r in db.execute("SELECT * FROM checkpoints ORDER BY domain") if r["domain"] in targets]
        if active:
            deferred={r["domain"]:dict(r) for r in db.execute("SELECT domain,retry_at,failures,last_error,deferred FROM search_targets WHERE run_id=?",(active["id"],))}
            for checkpoint in checkpoints:
                target=deferred.get(checkpoint["domain"])
                if target:
                    checkpoint.update(target)
                    if not target["deferred"]: checkpoint["resume_next"]=0
        quality=core.discovery_quality(db)
        review_cutoff=time.time()-cfg["recheck_days"]*86400
        review_confirmed=db.execute("SELECT count(*) FROM media WHERE state='review' AND verification_result='available' AND kind IN ('image','video') AND checked>=?",(review_cutoff,)).fetchone()[0]
        review_groups={"confirmed":review_confirmed,"inspection":counts.get("review",0)-review_confirmed}
        confidence={r["confidence"]:r["n"] for r in db.execute("""SELECT CASE WHEN verification_result='available' AND kind IN ('image','video') AND checked>=? THEN 'confirmed' WHEN manual_verified_at IS NOT NULL THEN 'manual' WHEN kind IN ('image','video') THEN 'probable' ELSE 'unknown' END AS confidence,count(*) AS n FROM media WHERE state IN ('triage','awaiting','review','approved','available','pending') GROUP BY confidence""",(review_cutoff,))}
        events=[dict(r) for r in db.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 20")]
        validation_events=[dict(r) for r in db.execute("SELECT * FROM activity WHERE kind='validation' ORDER BY id DESC LIMIT 20")]
        for event in events+validation_events: event["warnings"]=json.loads(event.pop("warnings_json"))
        queue=core.validation_queue(db,core.get_settings(db))
        searches=core.search_history(db)
        blacklist_count=db.execute("SELECT count(*) FROM non_media").fetchone()[0]
        blocks=[dict(r) for r in db.execute("SELECT provider,until,reason FROM validation_blocks WHERE until>? ORDER BY until",(time.time(),))]
        providers=[dict(r) for r in db.execute("SELECT provider,count(*) AS n FROM media WHERE state IN ('approved','available','pending') GROUP BY provider ORDER BY n DESC")]
    with JOB_LOCK: job=dict(JOB)
    if job.get("running") and job.get("wait_until"):
        remaining=max(0,job["wait_until"]-time.time())
        if job.get("wait_reason"):
            job["message"]=f"{job['wait_reason']} · próxima tentativa em {remaining:.0f}s."
        else:
            job["message"]=f"Aguardando {remaining:.0f}s (intervalo sorteado: {job.get('wait_delay',0)}s)."
    with VALIDATION_JOB_LOCK: validation=dict(VALIDATION_JOB)
    if validation.get("running") and validation.get("wait_until"):
        remaining=max(0,validation["wait_until"]-time.time())
        validation["message"]=f"Aguardando {remaining:.0f}s (intervalo sorteado: {validation.get('wait_delay',0)}s)."
    return {"quality":quality,"confidence":confidence,"review_groups":review_groups,"schedule":{"enabled":cfg["auto_search"],"hours":cfg["auto_hours"],"next_at":cfg["next_auto_at"]},"validation":validation,"validation_events":validation_events,"validation_queue":queue,"validation_blocks":blocks,"job":job,"counts":counts,"types":media_types,"checkpoints":checkpoints,"events":events,"providers":providers,"searches":searches,"blacklist_count":blacklist_count}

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

def stream_connection(host,timeout):
    """Pin a public IPv4 address, while preserving hostname TLS verification."""
    addresses=socket.getaddrinfo(host,443,socket.AF_INET,socket.SOCK_STREAM)
    ips=list(dict.fromkeys(a[4][0] for a in addresses))
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError("Destino não público.")
    conn=http.client.HTTPSConnection(host,443,timeout=timeout)
    conn._create_connection=lambda address,timeout,source_address: socket.create_connection((ips[0],443),timeout,source_address)
    return conn

def stream_range(value):
    if not value: return ""
    match=re.fullmatch(r"bytes=(\d{1,16})?-(\d{1,16})?",value)
    if not match or not (match[1] or match[2]): raise ValueError("Intervalo de mídia inválido.")
    if not match[1]:
        if int(match[2])<1: raise ValueError("Intervalo de mídia inválido.")
        return "bytes=-"+str(min(int(match[2]),core.MAX_STREAM_BYTES))
    start=int(match[1])
    end=min(int(match[2]) if match[2] else start+core.MAX_STREAM_BYTES-1,start+core.MAX_STREAM_BYTES-1)
    if end<start: raise ValueError("Intervalo de mídia inválido.")
    return f"bytes={start}-{end}"

def stream_headers(response,mode,range_value):
    mime=(response.getheader("Content-Type") or "").split(";",1)[0].strip().lower()
    allowed=core.STREAM_IMAGE_TYPES if mode=="preview" else core.STREAM_IMAGE_TYPES|core.STREAM_VIDEO_TYPES
    if mime not in allowed: raise ValueError("O provedor não retornou mídia direta. Abra o link original.")
    if (response.getheader("Content-Encoding") or "identity").lower()!="identity": raise ValueError("Formato de transmissão não suportado.")
    length=response.getheader("Content-Length") or ""
    if not re.fullmatch(r"[0-9]{1,12}",length) or not 0<int(length)<=core.MAX_STREAM_BYTES:
        raise ValueError("Tamanho não informado ou acima do limite de 128 MiB por resposta. Abra diretamente.")
    headers={"Content-Type":mime,"Content-Length":str(int(length))}
    if response.status==206:
        cr=response.getheader("Content-Range") or ""
        match=re.fullmatch(r"bytes (\d{1,16})-(\d{1,16})/(\d{1,16}|\*)",cr)
        if not range_value or not match or int(match[2])-int(match[1])+1!=int(length):
            raise ValueError("Intervalo de resposta não reconhecido.")
        headers["Content-Range"]=cr
    if response.getheader("Accept-Ranges")=="bytes" or response.status==206: headers["Accept-Ranges"]="bytes"
    return headers,int(length)

class ViewerConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(VIEWER_SOCKET))

def viewer_rpc(operation,body):
    conn=ViewerConnection("localhost",timeout=65 if operation=="start" else 15)
    try:
        conn.request("POST","/"+operation,json.dumps(body),{"Content-Type":"application/json"})
        r=conn.getresponse()
        content=r.read(2_000_001)
        if len(content)>2_000_000: raise ValueError("Resposta do visualizador excedeu o limite.")
        ctype=(r.getheader("Content-Type") or "").split(";",1)[0]
        if r.status==200 and operation=="frame" and ctype=="image/jpeg":
            return r.status,content,ctype
        if ctype!="application/json": raise ValueError("Resposta inválida do visualizador.")
        data=json.loads(content)
        if not isinstance(data,dict): raise ValueError("Resposta inválida do visualizador.")
        return r.status,data,"application/json; charset=utf-8"
    except (OSError,http.client.HTTPException,ValueError):
        return 503,{"error":"Visualizador isolado indisponível. Execute bash install-viewer.sh no servidor."},"application/json; charset=utf-8"
    finally: conn.close()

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
        image_sources=" ".join("https://"+host for host in sorted(core.PREVIEW_HOSTS))
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' blob: "+image_sources+"; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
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
    def serve_media_stream(self,route):
        # Authenticated caller chooses an item ID, not an arbitrary destination URL.
        try:
            params=dict(urllib.parse.parse_qsl(route.query,max_num_fields=3))
            mid,mode=int(params.get("id","")),params.get("mode","")
            if mode not in ("source","preview"): raise ValueError("Modo inválido.")
            range_value=stream_range(self.headers.get("Range",""))
            with core.db_open(DB) as db:
                row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
                url=core.stream_target(row,mode) if row else ""
                if not url:
                    self.response(404,{"error":"Nenhuma mídia direta autorizada para este item."}); return
                provider=row["provider"]
                cfg=core.get_settings(db)
                if core.validation_block(db,provider):
                    self.response(429,{"error":"Provedor suspenso. Aguarde o prazo de suspensão."}); return
        except (ValueError,sqlite_error()):
            self.response(400,{"error":"Consulta de mídia inválida."}); return
        with STREAM_LOCK:
            if provider in STREAM_PROVIDERS or len(STREAM_PROVIDERS)>=2:
                self.response(429,{"error":"Limite de transmissões simultâneas. Aguarde."}); return
            STREAM_PROVIDERS.add(provider)
        conn=None
        sent=False
        try:
            u=urllib.parse.urlsplit(url)
            # No following redirects, no forwarding browser credentials or cookies.
            if core.normalize_thumbnail(url,row["url"])!=url and core.normalize_url(url)!=url:
                raise ValueError("Destino de mídia inválido.")
            conn=stream_connection(u.hostname,cfg["validation_timeout"])
            headers={"Accept":"image/*, video/*","Accept-Encoding":"identity","User-Agent":"SpiderPics/0.1 (manual preview)"}
            if range_value: headers["Range"]=range_value
            conn.request("GET",u.path+("?" + u.query if u.query else ""),headers=headers)
            upstream=conn.getresponse()
            if upstream.status not in (200,206):
                if upstream.status in (401,403,429,451,503):
                    retry=core.retry_after_seconds(upstream.getheader("Retry-After"))
                    with core.db_open(DB) as db:
                        core.record_validation_block(db,provider,{"detail":f"HTTP {upstream.status}"+(f"; Retry-After: {retry}s" if retry else "")},cfg)
                self.response(502,{"error":f"Provedor retornou HTTP {upstream.status}. Abra diretamente ou tente mais tarde."}); return
            out,length=stream_headers(upstream,mode,range_value)
            self.send_response(upstream.status)
            for key,value in out.items(): self.send_header(key,value)
            for key,value in {"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Content-Security-Policy":"default-src 'none'; sandbox","Referrer-Policy":"no-referrer","Cross-Origin-Resource-Policy":"same-origin","Content-Disposition":"inline","Connection":"close"}.items(): self.send_header(key,value)
            self.end_headers()
            sent=True
            self.close_connection=True
            remaining=length
            while remaining:
                data=upstream.read(min(64*1024,remaining))
                if not data: break
                self.wfile.write(data)
                remaining-=len(data)
        except (OSError,http.client.HTTPException,ValueError,sqlite_error()) as exc:
            if not sent:
                self.response(502,{"error":str(exc) if isinstance(exc,ValueError) else "Falha temporária ao carregar mídia pelo servidor."})
        finally:
            if conn: conn.close()
            with STREAM_LOCK: STREAM_PROVIDERS.discard(provider)

    def serve_viewer(self,operation,body,sid):
        mid=int(body.get("id",""))
        payload={"owner":hashlib.sha256(sid.encode()).hexdigest(),"item":mid}
        if operation!="start":
            handle=body.get("handle","")
            if not isinstance(handle,str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,64}",handle):
                raise ValueError("Sessão inválida.")
            payload["handle"]=handle
        if operation=="action":
            payload.update({k:body[k] for k in ("action","x","y","delta","key") if k in body})
        provider=None
        if operation!="close":
            with core.db_open(DB) as db:
                row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
                if not row or not core.media_access_allowed(row):
                    self.response(403,{"error":"Item não autorizado para inspeção."}); return
                provider=row["provider"]
                cfg=core.get_settings(db)
                blocked=core.validation_block(db,provider)
                if operation=="start":
                    url=core.normalize_url(row["url"])
                    if not url: raise ValueError("Link inválido.")
                    payload.update(url=url,hosts=[h for h,p in core.HOSTS.items() if p==provider])
            if blocked:
                if operation!="start": viewer_rpc("close",payload)
                self.response(429,{"error":"Provedor suspenso. Aguarde o prazo de suspensão."}); return
        status,data,ctype=viewer_rpc(operation,payload)
        if provider and isinstance(data,dict) and data.get("blocked_code") in (401,403,429,451,503):
            code=data["blocked_code"]
            retry=core.retry_after_seconds(data.get("retry_after",""))
            with core.db_open(DB) as db:
                core.record_validation_block(db,provider,{"detail":f"HTTP {code}"+(f"; Retry-After: {retry}s" if retry else "")},cfg)
        if operation=="start" and status==200: log_activity("catalog",f"{provider} · item #{mid}: inspeção manual no navegador isolado.")
        self.response(status,data,ctype)
    def do_GET(self):
        if not self.verify_request(): return
        route=urllib.parse.urlsplit(self.path)
        if route.path in ("/","/app.js","/style.css"):
            files={"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript; charset=utf-8"),"/style.css":("style.css","text/css; charset=utf-8")}
            name,ctype=files[route.path]
            self.response(200,(ROOT/"static"/name).read_bytes(),ctype); return
        if route.path=="/healthz": self.response(200,{"ok":True}); return
        sid=session_id(self)
        if not sid: self.response(401,{"error":"Entre para acessar."}); return
        try:
            if route.path=="/api/viewer/frame":
                self.serve_viewer("frame",dict(urllib.parse.parse_qsl(route.query,max_num_fields=3)),sid)
            elif route.path=="/api/stream": self.serve_media_stream(route)
            elif route.path=="/api/status": self.response(200,snapshot())
            elif route.path=="/api/settings":
                with core.db_open(DB) as db: cfg=core.get_settings(db)
                cfg={k:cfg[k] for k in core.DEFAULTS}
                self.response(200,{"settings":cfg,"providers":core.PROVIDERS})
            elif route.path=="/api/media":
                p=dict(urllib.parse.parse_qsl(route.query,max_num_fields=10))
                view=p.get("view","catalog"); page=max(1,min(100000,int(p.get("page",1))))
                if view not in ("catalog","review","triage","unavailable"): raise ValueError("Filtro inválido")
                state={"catalog":"('approved','available','pending')","review":"('review')","triage":"('triage')","unavailable":"('unavailable')"}[view]
                term=p.get("q","")[:100]
                kind=p.get("kind","")
                if kind not in ("","image","video","unknown","folder"): raise ValueError("Tipo inválido")
                confidence=p.get("confidence","")
                if confidence not in ("","confirmed","manual","probable","unknown"): raise ValueError("Confiança inválida")
                review_group=p.get("review_group","")
                if review_group not in ("","confirmed","inspection") or review_group and view!="review": raise ValueError("Grupo de revisão inválido")
                category=p.get("category","")
                if category and category not in core.CATEGORIES: raise ValueError("Categoria inválida")
                with core.db_open(DB) as db:
                    where=f"state IN {state} AND (title LIKE ? OR provider LIKE ? OR metadata_name LIKE ? OR file_format LIKE ?)"+(" AND kind=?" if kind else "")+(" AND category=?" if category else "")
                    args=("%"+term+"%",)*4+((kind,) if kind else ())+((category,) if category else ())
                    cfg=core.get_settings(db)
                    cutoff=time.time()-cfg["recheck_days"]*86400
                    confirmed_sql="(verification_result='available' AND kind IN ('image','video') AND checked IS NOT NULL AND checked>=?)"
                    if review_group:
                        where+=" AND "+("NOT " if review_group=="inspection" else "")+confirmed_sql
                        args+=(cutoff,)
                    if confidence:
                        confidence_sql="CASE WHEN verification_result='available' AND kind IN ('image','video') AND checked>=? THEN 'confirmed' WHEN manual_verified_at IS NOT NULL THEN 'manual' WHEN kind IN ('image','video') THEN 'probable' ELSE 'unknown' END"
                        where+=" AND ("+confidence_sql+")=?"
                        args+=(cutoff,confidence)
                    total=db.execute("SELECT count(*) FROM media WHERE "+where,args).fetchone()[0]
                    items=[dict(r) for r in db.execute("SELECT * FROM media WHERE "+where+" ORDER BY CASE WHEN verification_result='available' AND kind IN ('image','video') THEN 0 WHEN kind IN ('image','video') THEN 1 ELSE 2 END,id DESC LIMIT 30 OFFSET ?",args+((page-1)*30,))]
                # Review records expose only metadata, not raw links, until authorization.
                for item in items:
                    item["approval_ready"]=core.approval_ready(item,cfg)
                    item["preview_url"]=core.preview_url(item)
                    item["server_page"]=core.media_access_allowed(item) and VIEWER_SOCKET.is_socket()
                    item["server_source"]=bool(core.stream_target(item,"source"))
                    item["server_preview"]=bool(core.stream_target(item,"preview"))
                    item.pop("thumbnail_url",None)
                    if view in ("review","triage") and not core.media_access_allowed(item): item.pop("url",None)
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
            if path in ("/api/viewer/start","/api/viewer/action","/api/viewer/close"):
                self.serve_viewer(path.rsplit("/",1)[-1],body,sid); return
            if path=="/api/start":
                start_cycle()
            elif path=="/api/pause":
                STOP.set()
                log_activity("search","Pausa solicitada.")
            elif path=="/api/validation/start": start_validation()
            elif path=="/api/validation/pause":
                VALIDATION_STOP.set()
                log_activity("validation","Pausa da verificação solicitada.")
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
                        db.execute("DELETE FROM search_runs WHERE phase!='complete'")
                        db.execute("DELETE FROM checkpoints"); save_key(db,"cursor",0)
                        core.log(db,"search","Posição redefinida e rodada pendente descartada; catálogo preservado.")
                    JOB.update(domain=None,page=None,message="Posição redefinida.")
            elif path=="/api/add":
                with core.db_open(DB) as db:
                    core.add_manual(db,body.get("url"),body.get("title"),body.get("kind"),body.get("authorized"),body.get("thumbnail_url",""))
                    core.log(db,"catalog","Link manual encaminhado à verificação antes da revisão.")
            elif path=="/api/triage/authorize":
                with core.db_open(DB) as db:
                    if core.authorize_triage(db,int(body["id"]),body.get("authorized")):
                        core.log(db,"catalog","Item de triagem autorizado e encaminhado à fila de verificação.")
            elif path=="/api/review/access":
                with core.db_open(DB) as db:
                    if not core.authorize_review_access(db,int(body["id"]),body.get("authorized")):
                        raise ValueError("Item não disponível para inspeção.")
                    core.log(db,"catalog","Acesso individual para revisão autorizado.")
            elif path=="/api/review/requeue":
                with core.db_open(DB) as db:
                    if not core.requeue_review(db,int(body["id"]),body.get("authorized")):
                        raise ValueError("Item não disponível para nova verificação.")
                    core.log(db,"validation","Item de revisão encaminhado à nova verificação, respeitando o prazo do provedor.")
            elif path=="/api/review":
                with core.db_open(DB) as db:
                    approved=body.get("approve") is True
                    if core.review(db,int(body["id"]),approved,body.get("authorized"),body.get("inspected"),body.get("media_kind")):
                        core.log(db,"catalog",("Mídia aprovada após inspeção manual." if body.get("inspected") is True else "Mídia aprovada após verificação.") if approved else "Mídia removida.")
                    else: raise ValueError("Item não está mais disponível para esta ação.")
            elif path=="/api/validate":
                if not VALIDATION_LOCK.acquire(blocking=False): raise ValueError("Já existe uma verificação em andamento.")
                try:
                    with VALIDATION_JOB_LOCK:
                        if VALIDATION_JOB["running"]: raise ValueError("Pause o worker antes de verificar individualmente.")
                    result=validate_one(int(body["id"]))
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
    recover_search()
    threading.Thread(target=scheduler_loop,daemon=True).start()
    serve_interfaces(BIND_IPS,PORT)

if __name__=="__main__": main()
