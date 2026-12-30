import tempfile, unittest, time, json, threading, urllib.request, urllib.parse
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import core, app

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"db.sqlite"
        core.initialize(self.path)
    def tearDown(self): self.tmp.cleanup()
    def test_multiple_bind_addresses(self):
        self.assertEqual(app.parse_bind_addresses("127.0.0.1, 192.168.10.5,100.64.1.2,127.0.0.1"),
                         ("127.0.0.1","192.168.10.5","100.64.1.2"))
        for address in ("0.0.0.0","8.8.8.8","127.0.0.1,invalid"):
            with self.assertRaises(ValueError): app.parse_bind_addresses(address)
    def test_host_header_multiple_listeners(self):
        handler=object.__new__(app.Handler)
        with patch.object(app,"BIND_IPS",("127.0.0.1","192.168.1.10")),patch.object(app,"PORT",3006):
            for host in ("127.0.0.1:3006","localhost:3006","192.168.1.10:3006"):
                handler.headers={"Host":host}
                self.assertTrue(handler.valid_host())
            handler.headers={"Host":"untrusted.invalid:3006"}
            self.assertFalse(handler.valid_host())
    def test_exact_host_and_https(self):
        self.assertIsNone(core.normalize_url("https://drive.google.com.evil.invalid/file/a"))
        self.assertIsNone(core.normalize_url("http://drive.google.com/file/d/x"))
        self.assertIsNone(core.normalize_url("https://drive.google.com:444/file/d/x"))
        self.assertEqual(core.normalize_url("https://drive.google.com/file/d/x"),"https://drive.google.com/file/d/x")
    def test_mega_supplied_key(self):
        self.assertIsNone(core.normalize_url("https://mega.nz/file/example"))
        self.assertTrue(core.normalize_url("https://mega.nz/file/example#0123456789abcdefghijk"))
    def test_unspecified_publication_not_catalogued(self):
        row={"url":"https://drive.google.com/file/d/x","title":"Beach photos.jpg","content":"Shared link"}
        self.assertIsNone(core.candidate_from_result(row,"drive.google.com"))
    def test_eligible_and_duplicate(self):
        row={"url":"https://drive.google.com/file/d/x","title":"Public gallery photograph.jpg","content":"Creative Commons"}
        with core.db_open(self.path) as db:
            a=core.record_results(db,"drive.google.com",[row,row])
            self.assertEqual(a["eligible"],1)
            self.assertEqual(a["new"],1)
            self.assertEqual(db.execute("SELECT state FROM media").fetchone()[0],"review")
    def test_sensitive_signal_blocks(self):
        row={"url":"https://drive.google.com/file/d/x","title":"Private video.mp4","content":"public domain"}
        self.assertIsNone(core.candidate_from_result(row,"drive.google.com"))
    def test_cross_domain(self):
        row={"url":"https://mega.nz/file/example#0123456789abcdefghijk","title":"Public gallery photograph.jpg","content":"Creative Commons"}
        self.assertIsNone(core.candidate_from_result(row,"drive.google.com"))
    def test_manual_authorization(self):
        with core.db_open(self.path) as db:
            with self.assertRaises(ValueError): core.add_manual(db,"https://drive.google.com/file/d/x","File","image",False)
            core.add_manual(db,"https://drive.google.com/file/d/x","File","image",True)
            self.assertEqual(db.execute("SELECT state FROM media").fetchone()[0],"approved")
    def test_config_limits(self):
        with core.db_open(self.path) as db:
            with self.assertRaises(ValueError): core.save_settings(db,{"interval":10})
            cfg=core.save_settings(db,{"interval":120,"domains":["mega.nz"],"pages":5})
            self.assertEqual(cfg["interval"],120)
            self.assertEqual(cfg["time_range"],"")
            with self.assertRaises(ValueError): core.save_settings(db,{"domains":["evil.invalid"]})
    def test_search_only_via_guard(self):
        responses=[(200,{"allowed":["bing"],"providers":[]}),(200,{"results":[]})]
        requests=[]
        class Response:
            def __init__(self,status,body):self.status=status;self.body=body
            def read(self,n):return json.dumps(self.body).encode()
        class Conn:
            def __init__(self,host,port,timeout):
                self.host=host; self.port=port
            def request(self,method,path,headers=None):requests.append(path)
            def getresponse(self):return Response(*responses.pop(0))
            def close(self):pass
        with patch.object(core.http.client,"HTTPConnection",Conn):
            core.guard_search(dict(core.DEFAULTS),"drive.google.com",1)
        self.assertEqual(requests[0],"/status")
        params=urllib.parse.parse_qs(urllib.parse.urlsplit(requests[1]).query)
        self.assertEqual(params["q"],["site:drive.google.com"])
        self.assertNotIn("time_range",params)
    def test_no_download_of_mega(self):
        self.assertEqual(core.validate_link("https://mega.nz/file/x#0123456789abcdefghijk",5)[0],"pending")
    def test_manual_discovery_checkpoint(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":1})
        row={"url":"https://drive.google.com/file/d/x","title":"Public gallery photo.jpg","content":"Creative Commons"}
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search",return_value={"results":[row],"unresponsive_engines":[]}):
            app.run_discovery()
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT page FROM checkpoints").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],1)
        self.assertFalse(app.JOB["running"])
    def test_unavailable_engines_preserve_checkpoint(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":1})
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search",return_value={"results":[],"unresponsive_engines":[["guard","busy"]]}):
            app.run_discovery()
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT page FROM checkpoints").fetchone()[0],1)

if __name__=="__main__": unittest.main(verbosity=2)
