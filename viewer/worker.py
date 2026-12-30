"""Manual, transient Chromium page inspection. Control only over a private Unix socket."""
import asyncio
import math
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit
from aiohttp import web
from playwright.async_api import async_playwright, Error as BrowserError, TimeoutError as BrowserTimeout
from egress import allowed_host

WIDTH,HEIGHT=1280,800
IDLE_SECONDS=120
MAX_SECONDS=1200
KEYS={"ArrowUp","ArrowDown","ArrowLeft","ArrowRight","PageUp","PageDown","Home","End","Tab","Enter","Escape","Space"}
SESSION=None
LOCK=asyncio.Lock()

def valid_url(value,hosts):
    try:
        u=urlsplit(value)
        return u.scheme=="https" and u.hostname in hosts and allowed_host(u.hostname) and not u.username and not u.password and u.port in (None,443)
    except (ValueError,TypeError): return False

def validate_action(data):
    action=data.get("action")
    if action=="click":
        x,y=data.get("x"),data.get("y")
        if type(x) not in (int,float) or type(y) not in (int,float) or not math.isfinite(x) or not math.isfinite(y) or not 0<=x<=1 or not 0<=y<=1: raise ValueError("Coordenadas inválidas")
        return action,min(WIDTH-1,int(x*WIDTH)),min(HEIGHT-1,int(y*HEIGHT))
    if action=="scroll":
        delta=data.get("delta")
        if type(delta) is not int or not -1200<=delta<=1200: raise ValueError("Rolagem inválida")
        return action,delta
    if action=="key" and data.get("key") in KEYS: return action,data["key"]
    raise ValueError("Ação inválida")

async def close_session():
    global SESSION
    current,SESSION=SESSION,None
    if current:
        for obj in (current.get("context"),current.get("browser")):
            if obj:
                try: await asyncio.wait_for(obj.close(),8)
                except Exception: pass
        if current.get("playwright"):
            try: await asyncio.wait_for(current["playwright"].stop(),8)
            except Exception: pass

def expired(current):
    now=time.monotonic()
    return now-current["last"]>IDLE_SECONDS or now-current["created"]>MAX_SECONDS

def error(message,status=400,**details):
    return web.json_response({"error":message,**details},status=status)

async def blocked_response(current):
    code,retry=current["blocked"]
    await close_session()
    return error("Acesso limitado pelo provedor. Navegador encerrado.",429,blocked_code=code,retry_after=retry)

async def start(data):
    global SESSION
    owner=data.get("owner","")
    item=data.get("item")
    hosts=data.get("hosts")
    url=data.get("url","")
    if not isinstance(owner,str) or not re.fullmatch("[a-f0-9]{64}",owner) or type(item) is not int or not isinstance(hosts,list) or not hosts or len(hosts)>20 or not all(isinstance(h,str) and allowed_host(h) for h in hosts) or not valid_url(url,hosts):
        return error("Endereço de inspeção inválido")
    if SESSION and not expired(SESSION) and SESSION["owner"]!=owner:
        return error("Já existe uma inspeção em andamento.",409)
    await close_session()
    now=time.monotonic()
    current={"owner":owner,"item":item,"hosts":hosts,"handle":secrets.token_urlsafe(24),"created":now,"last":now,"blocked":None}
    SESSION=current
    try:
        current["playwright"]=await async_playwright().start()
        current["browser"]=await current["playwright"].chromium.launch(
            headless=True,chromium_sandbox=True,timeout=20000,
            proxy={"server":"http://egress:3128","username":"spiderpics","password":os.environ["VIEWER_PROXY_TOKEN"]},
            args=["--proxy-bypass-list=<-loopback>","--disable-quic","--force-webrtc-ip-handling-policy=disable_non_proxied_udp","--disable-background-networking","--disk-cache-size=1","--media-cache-size=1","--mute-audio"],
        )
        context=current["context"]=await current["browser"].new_context(
            viewport={"width":WIDTH,"height":HEIGHT},accept_downloads=False,service_workers="block",ignore_https_errors=False,
        )
        page=current["page"]=await context.new_page()
        async def route_request(route):
            req=route.request
            try:
                u=urlsplit(req.url)
                if u.scheme!="https" or not u.hostname or not allowed_host(u.hostname) or u.port not in (None,443) or u.username or u.password:
                    await route.abort(); return
                if req.is_navigation_request() and req.frame==page.main_frame and not valid_url(req.url,hosts):
                    await route.abort(); return
                await route.continue_()
            except (BrowserError,ValueError): pass
        await context.route("**/*",route_request)
        # No unsolicited windows, downloads, prompts or external navigation.
        page.on("popup",lambda popup: asyncio.create_task(popup.close()))
        page.on("download",lambda download: asyncio.create_task(download.cancel()))
        page.on("dialog",lambda dialog: asyncio.create_task(dialog.dismiss()))
        def on_response(resp):
            try:
                if resp.status in (401,403,429,451,503) and resp.request.is_navigation_request() and resp.request.frame==page.main_frame:
                    current["blocked"]=(resp.status,str(resp.headers.get("retry-after",""))[:100])
            except BrowserError: pass
        page.on("response",on_response)
        try: await page.goto(url,wait_until="domcontentloaded",timeout=25000)
        except BrowserTimeout: pass
        if current["blocked"]: return await blocked_response(current)
        if not valid_url(page.url,hosts):
            await close_session()
            return error("A página redirecionou para fora dos endereços autorizados.",502)
        current["last"]=time.monotonic()
        return web.json_response({"handle":current["handle"],"width":WIDTH,"height":HEIGHT,"expires":MAX_SECONDS})
    except (BrowserError,OSError,KeyError,asyncio.TimeoutError):
        await close_session()
        return error("Não foi possível iniciar o Chromium isolado. Verifique o serviço do visualizador.",503)

async def rpc(request):
    global SESSION
    try: data=await request.json()
    except (ValueError,TypeError): return error("Solicitação inválida")
    if not isinstance(data,dict): return error("Solicitação inválida")
    async with LOCK:
        operation=request.match_info["operation"]
        if operation=="start": return await start(data)
        current=SESSION
        if not current or expired(current):
            await close_session(); return error("Sessão encerrada ou expirada.",410)
        if (data.get("handle"),data.get("owner"),data.get("item"))!=(current["handle"],current["owner"],current["item"]):
            return error("Sessão não encontrada.",404)
        if operation=="close":
            await close_session(); return web.json_response({"ok":True})
        if current["blocked"]: return await blocked_response(current)
        current["last"]=time.monotonic()
        page=current["page"]
        if not valid_url(page.url,current["hosts"]):
            await close_session(); return error("Página saiu dos endereços autorizados.",502)
        try:
            if operation=="frame":
                picture=await page.screenshot(type="jpeg",quality=65,timeout=6000)
                return web.Response(body=picture,content_type="image/jpeg",headers={"Cache-Control":"no-store"})
            if operation=="action":
                act,*args=validate_action(data)
                if act=="click": await page.mouse.click(*args)
                elif act=="scroll": await page.mouse.wheel(0,args[0])
                else: await page.keyboard.press(args[0])
                if current["blocked"]: return await blocked_response(current)
                return web.json_response({"ok":True})
        except ValueError: return error("Ação inválida")
        except BrowserError:
            await close_session(); return error("Visualizador desconectado.",502)
        return error("Ação desconhecida.",404)

async def janitor(app):
    async def loop():
        while True:
            await asyncio.sleep(15)
            async with LOCK:
                if SESSION and expired(SESSION): await close_session()
    task=asyncio.create_task(loop())
    yield
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    async with LOCK: await close_session()

if __name__=="__main__":
    if not os.environ.get("VIEWER_PROXY_TOKEN"): raise SystemExit("Token do visualizador ausente.")
    os.umask(0o077)
    Path("/tmp/home").mkdir(exist_ok=True)
    path=Path("/rpc/viewer.sock")
    path.unlink(missing_ok=True)
    app=web.Application(client_max_size=32768)
    app.router.add_post("/{operation:start|frame|action|close}",rpc)
    async def health(request): return web.json_response({"ok":True})
    app.router.add_get("/health",health)
    app.cleanup_ctx.append(janitor)
    web.run_app(app,path=str(path),access_log=None,print=None)
