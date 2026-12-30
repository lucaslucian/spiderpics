"""Restricted HTTPS CONNECT relay for the isolated browser network."""
import base64
import hmac
import ipaddress
import os
import re
import select
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Public provider origins and their common asset/CDN domains. No arbitrary web proxy.
SUFFIXES = (
    "google.com","googleapis.com","googleusercontent.com","gstatic.com","goo.gl","googlevideo.com","ggpht.com",
    "mega.nz","mega.co.nz","mega.io","mediafire.com","mediafireusercontent.com",
    "dropbox.com","dropboxusercontent.com","dropboxstatic.com",
    "live.com","1drv.ms","onedrive.com","microsoft.com","microsoftonline.com","office.com","office.net","msocdn.com","sharepoint.com",
    "4shared.com","4shared.net","gofile.io","pixeldrain.com","pcloud.com","pcloud.link",
    "box.com","boxcdn.net","boxcloud.com","yandex.com","yandex.ru","yandex.net","yastatic.net","yadi.sk",
    "proton.me","protonmail.com","protonmail.ch","protoncdn.com",
)
SLOTS = threading.BoundedSemaphore(32)

def allowed_host(host):
    return bool(re.fullmatch(r"[a-z0-9.-]{1,253}",host) and any(host==d or host.endswith("."+d) for d in SUFFIXES))

def public_destination(authority):
    match=re.fullmatch(r"([a-zA-Z0-9.-]{1,253}):443",authority)
    if not match or not allowed_host(match[1].lower()):
        raise ValueError("Destino não permitido")
    host=match[1].lower()
    ips=list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(host,443,socket.AF_INET,socket.SOCK_STREAM)))
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError("Destino não público")
    return ips[0]

class Relay(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def log_message(self,*args): pass
    def reply(self,status,challenge=False):
        self.send_response(status)
        if challenge: self.send_header("Proxy-Authenticate",'Basic realm="SpiderPics viewer"')
        self.send_header("Content-Length","0")
        self.send_header("Connection","close")
        self.end_headers()
        self.close_connection=True
    def do_CONNECT(self):
        token=os.environ.get("VIEWER_PROXY_TOKEN","")
        expected="Basic "+base64.b64encode(("spiderpics:"+token).encode()).decode()
        if not token or not hmac.compare_digest(self.headers.get("Proxy-Authorization",""),expected):
            self.reply(407,True); return
        if not SLOTS.acquire(blocking=False):
            self.reply(503); return
        upstream=None
        try:
            try: upstream=socket.create_connection((public_destination(self.path),443),timeout=10)
            except (ValueError,OSError):
                self.reply(403); return
            self.send_response(200,"Connection established")
            self.end_headers()
            self.close_connection=True
            self.connection.settimeout(20)
            upstream.settimeout(20)
            while True:
                ready,_,_=select.select([self.connection,upstream],[],[],40)
                if not ready: break
                for source in ready:
                    data=source.recv(65536)
                    if not data: return
                    (upstream if source is self.connection else self.connection).sendall(data)
        except (OSError,ValueError): pass
        finally:
            if upstream: upstream.close()
            SLOTS.release()
    def do_GET(self): self.reply(405)
    do_POST=do_GET

if __name__=="__main__":
    if not os.environ.get("VIEWER_PROXY_TOKEN"): raise SystemExit("Token do proxy ausente.")
    ThreadingHTTPServer(("0.0.0.0",3128),Relay).serve_forever()
