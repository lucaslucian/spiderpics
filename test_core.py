import tempfile, unittest, time, json, threading, urllib.request, urllib.parse
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import core, app

def add_catalog_fixture(db,url,title,kind,authorized,thumbnail=""):
    core.add_manual(db,url,title,kind,authorized,thumbnail)
    db.execute("UPDATE media SET state='approved',access_authorized=1,manual_verified_at=? WHERE url=?",(time.time(),core.normalize_url(url)))

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"db.sqlite"
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            db.execute("UPDATE settings SET value='[]' WHERE key='search_profiles'")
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
    def test_unspecified_publication_goes_to_triage_without_network(self):
        row={"url":"https://drive.google.com/file/d/x","title":"Beach photos.jpg","content":"Shared link"}
        self.assertEqual(core.candidate_from_result(row,"drive.google.com")["state"],"triage")
        with core.db_open(self.path) as db,patch.object(core,"provider_metadata") as probe:
            self.assertEqual(core.record_results(db,"drive.google.com",[row])["triage"],1)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            self.assertIsNone(core.next_validation_item(db,core.get_settings(db)))
            self.assertEqual(core.review(db,mid,True,True),0)
            with self.assertRaises(ValueError): core.authorize_triage(db,mid,False)
            self.assertEqual(core.authorize_triage(db,mid,True),1)
            self.assertEqual(core.next_validation_item(db,core.get_settings(db))["id"],mid)
            probe.assert_not_called()
    def test_generic_provider_pages_filtered_before_network(self):
        urls=("https://drive.google.com/drive/my-drive","https://photos.google.com/settings","https://dropbox.com/help","https://pixeldrain.com/api","https://pcloud.com/pricing","https://mediafire.com/login","https://gofile.io/faq","https://onedrive.live.com/about","https://4shared.com/terms","https://box.com/support","https://disk.yandex.com/client","https://drive.proton.me/signup")
        with core.db_open(self.path) as db,patch.object(core,"provider_metadata") as metadata:
            for url in urls:
                self.assertTrue(core.generic_provider_url(url),url)
                host=urllib.parse.urlsplit(url).hostname
                result=core.record_results(db,host,[{"url":url,"title":"Public gallery","content":"Creative Commons"}])
                self.assertEqual((result["blocked"],result["eligible"]),(1,0),url)
                self.assertTrue(core.excluded_url(db,core.normalize_url(url)),url)
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],0)
            metadata.assert_not_called()
        for url in ("https://drive.google.com/file/d/x/view","https://photos.google.com/share/abc","https://dropbox.com/s/abc/photo.jpg","https://pixeldrain.com/u/abc","https://pcloud.com/publink/show?code=abc","https://gofile.io/d/abc","https://1drv.ms/u/s!abc","https://mega.nz/file/example#0123456789abcdefghijk"):
            self.assertFalse(core.generic_provider_url(url),url)
    def test_pre_review_validation_and_migration(self):
        with core.db_open(self.path) as db:
            for suffix in ("ok","blocked","old"):
                core.record_results(db,"drive.google.com",[{"url":"https://drive.google.com/file/d/"+suffix,"title":"Public gallery","content":"Creative Commons"}])
            ids=[r["id"] for r in db.execute("SELECT id FROM media ORDER BY id")]
            db.execute("UPDATE media SET state='review' WHERE id=?",(ids[2],))
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT state FROM media WHERE id=?",(ids[2],)).fetchone()[0],"awaiting")
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("available","image/png")):
                result=core.validate_approved(db,ids[0],5)
            self.assertEqual(result["state"],"review")
            row=db.execute("SELECT * FROM media WHERE id=?",(ids[0],)).fetchone()
            self.assertEqual((row["kind"],row["metadata_mime"],row["verification_result"]),("image","image/png","available"))
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("pending","HTTP 429; acesso não confirmado")):
                result=core.validate_approved(db,ids[1],5)
            self.assertEqual(result["state"],"awaiting")
            core.record_validation_block(db,"Google Drive",result,core.get_settings(db))
            self.assertIsNone(core.next_validation_item(db,core.get_settings(db)))
            self.assertEqual(core.review(db,ids[1],True,True),0)
            self.assertEqual(core.review(db,ids[0],True,True),1)
            self.assertEqual(db.execute("SELECT state FROM media WHERE id=?",(ids[0],)).fetchone()[0],"available")
    def test_missing_links_removed_without_blacklisting_and_rediscovered(self):
        url="https://drive.google.com/file/d/missing"
        row={"url":url,"title":"Public gallery photo.jpg","content":"Creative Commons"}
        with core.db_open(self.path) as db:
            core.record_results(db,"drive.google.com",[row])
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("unavailable","HTTP 404")):
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"awaiting")
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"awaiting")
                db.execute("UPDATE media SET checked=?",(time.time()-86401,))
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"removed")
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],0)
            self.assertFalse(core.excluded_url(db,url))
            self.assertEqual(core.record_results(db,"drive.google.com",[row])["eligible"],1)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("unavailable","HTTP 410")):
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"removed")
            self.assertFalse(core.excluded_url(db,url))
    def test_temporary_errors_do_not_delete_or_confirm_missing(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://drive.google.com/file/d/missing","Photo","image",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"provider_metadata",return_value=None):
                for state,detail in (("unavailable","HTTP 404"),("pending","HTTP 403; acesso não confirmado"),("pending","HTTP 429"),("pending","Falha temporária"),("unavailable","HTTP 404")):
                    with patch.object(core,"validate_link",return_value=(state,detail)):
                        self.assertEqual(core.validate_approved(db,mid,5)["state"],"pending")
                self.assertEqual(db.execute("SELECT verification_result FROM media").fetchone()[0],"missing")
            with patch.object(core,"provider_metadata",return_value=core.metadata_error("API",404)):
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"pending")
            self.assertEqual(db.execute("SELECT verification_result FROM media").fetchone()[0],"pending")
    def test_page_diagnostics_and_validation_log(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":1})
            run=core.begin_search(db)
            target=db.execute("SELECT * FROM search_targets").fetchone()
            eligible={"url":"https://drive.google.com/file/d/yes","title":"Public gallery photo.jpg"}
            rows=[eligible,eligible,{"url":"https://drive.google.com/file/d/no","title":"A photo"},{"url":"https://drive.google.com/drive/my-drive"},{"url":"https://else.invalid/file"}]
            core.save_search_page(db,run["id"],target,{"results":rows},json.loads(run["config"]))
        with core.db_open(self.path) as db:
            self.assertTrue(core.process_search_page(db,run["id"]))
            stats=core.search_history(db)[0]["stats"]
            self.assertEqual([stats[k] for k in ("eligible","duplicates","triage","unqualified","blocked","invalid")],[1,1,1,0,1,1])
            queue=core.validation_queue(db,core.get_settings(db))
            self.assertEqual(queue,{"total":1,"suspended":0,"ready":1,"retry":0,"triage":1})
            core.log(db,"validation","Teste do worker")
            core.record_validation_block(db,"Google Drive",{"detail":"HTTP 403"},core.get_settings(db))
            queue=core.validation_queue(db,core.get_settings(db))
            self.assertEqual(queue,{"total":1,"suspended":1,"ready":0,"retry":0,"triage":1})
        with patch.object(app,"DB",self.path):
            result=app.snapshot()
            self.assertEqual(len(result["validation_events"]),2)
            self.assertEqual(result["validation_queue"]["suspended"],1)
    def test_editable_prefixes_and_independent_checkpoints(self):
        self.assertEqual(set(core.SEARCH_DOMAINS),set(core.SEARCH_PREFIXES))
        with core.db_open(self.path) as db:
            for invalid in ("example.invalid/files/","drive.google.com/file/d/?key=x","drive.google.com/a/../b","http://drive.google.com/file/d/"):
                with self.assertRaises(ValueError):
                    core.save_settings(db,{"search_prefixes":{"drive.google.com":[invalid]}})
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":1,"search_prefixes":{"drive.google.com":["site:https://drive.google.com/file/d/","drive.google.com/open"]}})
            self.assertEqual(cfg["search_prefixes"]["drive.google.com"],["drive.google.com/file/d/","drive.google.com/open"])
            run=core.begin_search(db)
            targets=db.execute("SELECT domain,next_page FROM search_targets ORDER BY seq").fetchall()
            self.assertEqual([tuple(r) for r in targets],[("drive.google.com/file/d/",1),("drive.google.com/open",1)])
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"search_prefixes":{"drive.google.com":["drive.google.com/file/d/"]}})
            self.assertEqual(db.execute("SELECT count(*) FROM search_targets").fetchone()[0],2)
    def test_prefix_migration_preserves_pending_and_nongeneric_exclusions(self):
        with core.db_open(self.path) as db:
            db.execute("DELETE FROM settings WHERE key='prefix_strategy_v1'")
            core.exclude_url(db,"https://drive.google.com/drive/my-drive","Página genérica do provedor, não é um link de mídia.")
            core.exclude_url(db,"https://drive.google.com/file/report.pdf","Extensão .pdf")
            add_catalog_fixture(db,"https://drive.google.com/file/d/manual","Licensed","image",True)
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":1})
            run=core.begin_search(db)
            target=db.execute("SELECT * FROM search_targets").fetchone()
            core.save_search_page(db,run["id"],target,{"results":[{"url":"https://drive.google.com/file/d/x","title":"Photo"}]},cfg)
            # Simulate an old run whose configuration did not include prefixes.
            cfg.pop("search_prefixes")
            db.execute("UPDATE search_runs SET config=?",(json.dumps(cfg),))
        core.initialize(self.path)
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            self.assertEqual(core.active_search(db)["phase"],"processing")
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE payload IS NOT NULL AND processed=0").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM non_media").fetchone()[0],1)
            self.assertTrue(core.excluded_url(db,"https://drive.google.com/file/report.pdf"))
            self.assertEqual(db.execute("SELECT count(*) FROM media WHERE state='approved'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM checkpoints").fetchone()[0],0)
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(app.STOP,"wait",return_value=False),patch.object(core,"guard_search",return_value={"results":[]}) as search:
            app.run_discovery()
            search.assert_called_once()
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM media WHERE state='triage'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM search_runs WHERE phase='complete'").fetchone()[0],2)
    def test_unknown_share_routes_not_blacklisted(self):
        with core.db_open(self.path) as db:
            url="https://drive.google.com/alternative/abc"
            result=core.record_results(db,"drive.google.com/file/d/",[{"url":url,"title":"Foto"}])
            self.assertEqual((result["triage"],result["blocked"]),(1,0))
            self.assertFalse(core.excluded_url(db,url))
    def test_triage_api_hides_link_and_preview(self):
        url="https://drive.google.com/file/d/example"
        with core.db_open(self.path) as db:
            core.record_results(db,"drive.google.com",[{"url":url,"title":"Photo "+url,"thumbnail":"https://drive.google.com/thumbnail?id=example"}])
        handler=object.__new__(app.Handler)
        handler.path="/api/media?view=triage"
        with patch.object(app,"DB",self.path),patch.object(app,"session_id",return_value="test"),patch.object(handler,"verify_request",return_value=True),patch.object(handler,"response") as response:
            handler.do_GET()
            self.assertEqual(response.call_args.args[0],200)
            obj=response.call_args.args[1]["items"][0]
            self.assertNotIn("url",obj)
            self.assertNotIn("thumbnail_url",obj)
            self.assertNotIn(url,obj["title"])
            self.assertEqual(obj["preview_url"],"")
    def test_review_inspection_is_separate_from_approval(self):
        with core.db_open(self.path) as db:
            url="https://drive.google.com/file/d/demo"
            thumb="https://drive.google.com/thumbnail?id=demo"
            core.record_results(db,"drive.google.com",[{"url":url,"title":"Public gallery photo.jpg","thumbnail":thumb}])
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("pending","Página HTML acessível; tipo de mídia não confirmado")):
                core.validate_approved(db,mid,5)
            row=db.execute("SELECT * FROM media").fetchone()
            self.assertFalse(core.media_access_allowed(row))
            self.assertFalse(core.stream_target(row,"preview"))
            with self.assertRaises(ValueError): core.authorize_review_access(db,mid,False)
            self.assertEqual(core.authorize_review_access(db,mid,True),1)
            row=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual(row["state"],"review")
            self.assertEqual(core.preview_url(row),thumb)
            self.assertEqual(core.stream_target(row,"preview"),thumb)
            self.assertEqual(core.stream_target(row,"source"),"")
        handler=object.__new__(app.Handler)
        handler.path="/api/media?view=review"
        with patch.object(app,"DB",self.path),patch.object(app,"session_id",return_value="test"),patch.object(handler,"verify_request",return_value=True),patch.object(handler,"response") as response:
            handler.do_GET()
            obj=response.call_args.args[1]["items"][0]
            self.assertEqual(obj["url"],url)
            self.assertTrue(obj["server_preview"])
            self.assertFalse(obj["server_source"])
    def test_share_page_not_advertised_as_direct_media(self):
        with core.db_open(self.path) as db:
            url="https://www.dropbox.com/scl/fi/example/photo.jpg"
            add_catalog_fixture(db,url,"Photo.jpg","image",True)
            row=db.execute("SELECT * FROM media WHERE url=?",(url,)).fetchone()
            self.assertEqual(core.preview_url(row),"")
            self.assertEqual(core.stream_target(row,"source"),"")
            db.execute("UPDATE media SET metadata_mime='image/jpeg',metadata_source='HTTP HEAD' WHERE url=?",(url,))
            row=db.execute("SELECT * FROM media WHERE url=?",(url,)).fetchone()
            self.assertEqual(core.stream_target(row,"source"),url)
            db.execute("UPDATE media SET metadata_source='Dropbox (HTML)',thumbnail_url='https://www.dropbox.com/thumbnail/example' WHERE url=?",(url,))
            row=db.execute("SELECT * FROM media WHERE url=?",(url,)).fetchone()
            self.assertEqual(core.preview_url(row),"https://www.dropbox.com/thumbnail/example")
            self.assertEqual(core.stream_target(row,"source"),"")

    def test_proxy_rejects_html_and_unbounded_bytes(self):
        from unittest.mock import Mock
        response=Mock(status=200)
        for mime,length,encoding in (("text/html","1024","identity"),("image/svg+xml","1024","identity"),("image/png",str(core.MAX_STREAM_BYTES+1),"identity"),("image/png","1024","gzip"),("image/png","","identity")):
            response.getheader.side_effect={"Content-Type":mime,"Content-Length":length,"Content-Encoding":encoding}.get
            with self.assertRaises(ValueError): app.stream_headers(response,"preview","")
        response.getheader.side_effect={"Content-Type":"image/png","Content-Length":"4"}.get
        headers,size=app.stream_headers(response,"preview","")
        self.assertEqual((headers["Content-Type"],size),("image/png",4))
        response.status=206
        response.getheader.side_effect={"Content-Type":"video/mp4","Content-Length":"4","Content-Range":"bytes 0-3/10"}.get
        self.assertEqual(app.stream_headers(response,"source","bytes=0-3")[1],4)
        with self.assertRaises(ValueError): app.stream_headers(response,"source","")
        with self.assertRaises(ValueError): app.stream_range("bytes=0-1,3-4")
        self.assertEqual(app.stream_range("bytes=0-"),f"bytes=0-{core.MAX_STREAM_BYTES-1}")
    def test_proxy_blocks_private_resolution(self):
        import socket
        with patch.object(app.socket,"getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443))]),patch.object(app.http.client,"HTTPSConnection") as conn:
            with self.assertRaises(ValueError): app.stream_connection("drive.google.com",5)
            conn.assert_not_called()
    def test_proxy_only_streams_authorized_known_media(self):
        from unittest.mock import Mock
        from io import BytesIO
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://drive.google.com/public/demo.jpg","Authorized photo","image",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
        handler=object.__new__(app.Handler)
        handler.headers={}
        handler.wfile=BytesIO()
        connection=Mock()
        upstream=Mock(status=200)
        upstream.getheader.side_effect={"Content-Type":"image/jpeg","Content-Length":"4"}.get
        upstream.read.return_value=b"data"
        connection.getresponse.return_value=upstream
        route=urllib.parse.urlsplit(f"/api/stream?id={mid}&mode=source")
        with patch.object(app,"DB",self.path),patch.object(app,"stream_connection",return_value=connection),patch.object(handler,"send_response"),patch.object(handler,"send_header"),patch.object(handler,"end_headers"),patch.object(handler,"response") as error:
            handler.serve_media_stream(route)
            self.assertEqual(handler.wfile.getvalue(),b"data")
            self.assertEqual(connection.request.call_args.args[:2],("GET","/public/demo.jpg"))
            error.assert_not_called()
            connection.close.assert_called_once()
            # HTML/redirects return an error without reading body.
            upstream.status=302
            upstream.read.reset_mock()
            handler.serve_media_stream(route)
            upstream.read.assert_not_called()
            self.assertEqual(error.call_args.args[0],502)
        self.assertFalse(app.STREAM_PROVIDERS)
    def test_viewer_requires_authorization_and_uses_database_url(self):
        from unittest.mock import Mock
        with core.db_open(self.path) as db:
            row={"url":"https://drive.google.com/file/d/example","title":"Photo"}
            core.record_results(db,"drive.google.com",[row])
            mid=db.execute("SELECT id FROM media").fetchone()[0]
        handler=object.__new__(app.Handler)
        with patch.object(app,"DB",self.path),patch.object(handler,"response") as response,patch.object(app,"viewer_rpc",return_value=(200,{"handle":"a"*32},"application/json")) as rpc:
            handler.serve_viewer("start",{"id":mid,"url":"https://else.invalid"},"session")
            self.assertEqual(response.call_args.args[0],403)
            rpc.assert_not_called()
            with core.db_open(self.path) as db:
                db.execute("UPDATE media SET state='review'")
                core.authorize_review_access(db,mid,True)
            handler.serve_viewer("start",{"id":mid,"url":"https://else.invalid"},"session")
            request=rpc.call_args.args[1]
            self.assertEqual(request["url"],row["url"])
            self.assertEqual(request["hosts"],["drive.google.com"])
            self.assertNotEqual(request["owner"],"session")
            self.assertEqual(response.call_args.args[0],200)
            with core.db_open(self.path) as db:
                core.record_validation_block(db,"Google Drive",{"detail":"HTTP 429"},core.get_settings(db))
            rpc.reset_mock()
            handler.serve_viewer("start",{"id":mid},"session")
            rpc.assert_not_called()
            self.assertEqual(response.call_args.args[0],429)
    def test_rotate_five_pages_resume_and_cap_at_fifteen(self):
        with core.db_open(self.path) as db:
            cfg=core.save_settings(db,{"domains":["drive.google.com","gofile.io"]})
            self.assertEqual((cfg["batch_pages"],cfg["pages"],cfg["time_range"]),(5,15,"month"))
            with self.assertRaises(ValueError): core.save_settings(db,{"batch_pages":0})
        calls=[]
        def response(cfg,domain,page):
            self.assertEqual(cfg["time_range"],"month")
            calls.append((domain,page))
            if len(calls)==7: app.STOP.set()
            return {"results":[{"url":f"https://{domain}{page}","title":"Public gallery photo.jpg","content":"Creative Commons"}],"unresponsive_engines":[]}
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search",side_effect=response),patch.object(app.STOP,"wait",return_value=False):
            app.run_discovery()
            with core.db_open(self.path) as db:
                steps=db.execute("SELECT collected FROM search_targets ORDER BY seq").fetchall()
                self.assertEqual([r[0] for r in steps],[5,2])
            core.initialize(self.path)
            app.STOP.clear()
            app.run_discovery()
        expected=[(d,p) for start in (1,6,11) for d in ("drive.google.com/file/d/","gofile.io/d/") for p in range(start,start+5)]
        self.assertEqual(calls,expected)
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE processed=1").fetchone()[0],30)
            self.assertEqual([tuple(r) for r in db.execute("SELECT collected,done FROM search_targets ORDER BY seq")],[(15,1),(15,1)])
            run=core.begin_search(db)
            self.assertEqual([r[0] for r in db.execute("SELECT next_page FROM search_targets WHERE run_id=? ORDER BY seq",(run["id"],))],[1,1])
    def test_rotation_migration_keeps_old_pages_and_catalog(self):
        with core.db_open(self.path) as db:
            db.execute("DELETE FROM settings WHERE key='rotation_strategy_v1'")
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":0,"time_range":""})
            run=core.begin_search(db)
            target=db.execute("SELECT * FROM search_targets").fetchone()
            core.save_search_page(db,run["id"],target,{"results":[{"url":"https://drive.google.com/file/d/old","title":"Public gallery"}]},cfg)
            cfg.pop("batch_pages")
            db.execute("UPDATE search_runs SET config=?",(json.dumps(cfg),))
            add_catalog_fixture(db,"https://drive.google.com/file/d/manual","My photo","image",True)
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            self.assertEqual(core.active_search(db)["phase"],"processing")
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE payload IS NOT NULL AND processed=0").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM media WHERE state='approved'").fetchone()[0],1)
            cfg=core.get_settings(db)
            self.assertEqual((cfg["batch_pages"],cfg["pages"],cfg["time_range"]),(5,15,"month"))
            core.save_settings(db,{"domains":["drive.google.com"],"batch_pages":3,"pages":12,"time_range":"week"})
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            cfg=core.get_settings(db)
            self.assertEqual((cfg["batch_pages"],cfg["pages"],cfg["time_range"]),(3,12,"week"))
    def test_eligible_and_duplicate(self):
        row={"url":"https://drive.google.com/file/d/x","title":"Public gallery photograph.jpg","content":"Creative Commons"}
        with core.db_open(self.path) as db:
            a=core.record_results(db,"drive.google.com",[row,row])
            self.assertEqual(a["eligible"],1)
            self.assertEqual(a["new"],1)
            self.assertEqual(db.execute("SELECT state FROM media").fetchone()[0],"awaiting")
    def test_sensitive_signal_blocks(self):
        row={"url":"https://drive.google.com/file/d/x","title":"Private video.mp4","content":"public domain"}
        self.assertIsNone(core.candidate_from_result(row,"drive.google.com"))
    def test_cross_domain(self):
        row={"url":"https://mega.nz/file/example#0123456789abcdefghijk","title":"Public gallery photograph.jpg","content":"Creative Commons"}
        self.assertIsNone(core.candidate_from_result(row,"drive.google.com"))
    def test_persistent_non_media_blacklist(self):
        url="https://drive.google.com/file/report.pdf"
        row={"url":url,"title":"Public gallery video","content":"Creative Commons"}
        with core.db_open(self.path) as db:
            result=core.record_results(db,"drive.google.com",[row])
            self.assertEqual((result["blocked"],result["newly_blocked"],result["eligible"]),(1,1,0))
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            with patch.object(core,"candidate_from_result") as classify:
                result=core.record_results(db,"drive.google.com",[row])
                classify.assert_not_called()
            self.assertEqual((result["blocked"],result["newly_blocked"]),(1,0))
            self.assertEqual(db.execute("SELECT count(*) FROM non_media").fetchone()[0],1)
            with self.assertRaises(ValueError): add_catalog_fixture(db,url,"Report","image",True)
    def test_unknown_links_not_blacklisted(self):
        rows=[{"url":"https://drive.google.com/file/d/x","title":"Unknown file"},{"url":"https://drive.google.com/file/d/y","title":"Public gallery photo.pdf","content":"Creative Commons"}]
        with core.db_open(self.path) as db:
            core.record_results(db,"drive.google.com",rows)
            self.assertEqual(db.execute("SELECT count(*) FROM non_media").fetchone()[0],0)
        self.assertFalse(core.non_media_type("text/html"))
        self.assertFalse(core.non_media_type("application/octet-stream"))
        self.assertFalse(core.non_media_type("text/plain"))
        self.assertTrue(core.non_media_type("application/pdf"))
    def test_head_non_media_blacklist_and_type_correction(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://drive.google.com/file/d/x","Unknown","image",True)
            add_catalog_fixture(db,"https://drive.google.com/file/d/y","Unknown","image",True)
            items=db.execute("SELECT id,url FROM media ORDER BY id").fetchall()
            with patch.object(core,"validate_link",return_value=("nonmedia","application/pdf")):
                self.assertEqual(core.validate_approved(db,items[0]["id"],5)["state"],"nonmedia")
            self.assertTrue(core.excluded_url(db,items[0]["url"]))
            with patch.object(core,"validate_link",return_value=("available","video/mp4")):
                core.validate_approved(db,items[1]["id"],5)
            self.assertEqual(db.execute("SELECT kind FROM media WHERE id=?",(items[1]["id"],)).fetchone()[0],"video")
            db.execute("UPDATE media SET state='approved' WHERE id=?",(items[0]["id"],))
            with patch.object(core,"validate_link") as probe:
                self.assertEqual(core.validate_approved(db,items[0]["id"],5)["state"],"nonmedia")
                probe.assert_not_called()
    def test_manual_authorization(self):
        with core.db_open(self.path) as db:
            with self.assertRaises(ValueError): core.add_manual(db,"https://drive.google.com/file/d/x","File","image",False)
            core.add_manual(db,"https://drive.google.com/file/d/x","File","image",True)
            row=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual((row["state"],row["access_authorized"]),("awaiting",1))
            self.assertEqual(core.review(db,row["id"],True,True),0)
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("available","image/png")):
                self.assertEqual(core.validate_approved(db,row["id"],5)["state"],"review")
            self.assertEqual(core.review(db,row["id"],True,True),1)

    def test_approval_requires_fresh_verification_or_explicit_inspection(self):
        url="https://drive.google.com/file/d/x"
        with core.db_open(self.path) as db:
            core.record_results(db,"drive.google.com",[{"url":url,"title":"Public gallery photo.jpg","content":"Creative Commons"}])
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("pending","Página HTML acessível; tipo de mídia não confirmado")):
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"review")
            with self.assertRaises(ValueError): core.review(db,mid,True,True)
            with self.assertRaises(ValueError): core.review(db,mid,True,True,True,"image")
            core.authorize_review_access(db,mid,True)
            with self.assertRaises(ValueError): core.review(db,mid,True,True,True,"unknown")
            self.assertEqual(core.review(db,mid,True,True,True,"image"),1)
            item=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual((item["state"],item["verification_result"],item["kind"]),("approved","pending","image"))
            self.assertIsNotNone(item["manual_verified_at"])
            self.assertFalse(core.approval_ready(item,core.get_settings(db)))

    def test_stale_verification_requeue_preserves_check_time(self):
        with core.db_open(self.path) as db:
            core.add_manual(db,"https://drive.google.com/file/d/old","Photo","image",True)
            checked=time.time()-8*86400
            db.execute("UPDATE media SET state='review',verification_result='available',checked=?",(checked,))
            item=db.execute("SELECT * FROM media").fetchone()
            self.assertFalse(core.approval_ready(item,core.get_settings(db)))
            with self.assertRaises(ValueError): core.review(db,item["id"],True,True)
            with self.assertRaises(ValueError): core.requeue_review(db,item["id"],False)
            self.assertEqual(core.requeue_review(db,item["id"],True),1)
            item=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual((item["state"],item["checked"]),("awaiting",checked))

    def test_approval_migration_preserves_confirmed_and_requeues_unconfirmed(self):
        with core.db_open(self.path) as db:
            for suffix in ("ok","old","unchecked"):
                core.add_manual(db,"https://drive.google.com/file/d/"+suffix,"Photo","image",True)
            db.execute("UPDATE media SET state='approved'")
            db.execute("UPDATE media SET checked=?,verification_result='available' WHERE url LIKE '%/ok'",(time.time(),))
            db.execute("UPDATE media SET checked=?,verification_result='pending' WHERE url LIKE '%/old'",(time.time(),))
            db.execute("DELETE FROM settings WHERE key='approval_gate_v1'")
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT state FROM media ORDER BY id")],["approved","review","awaiting"])
            self.assertEqual(db.execute("SELECT count(*) FROM media WHERE access_authorized=1").fetchone()[0],3)

    def test_review_groups_api_separates_recent_and_inconclusive(self):
        with core.db_open(self.path) as db:
            for suffix in ("ok","pending","old"):
                core.add_manual(db,"https://drive.google.com/file/d/"+suffix,"Photo","image",True)
            db.execute("UPDATE media SET state='review',checked=?,verification_result='pending'",(time.time(),))
            db.execute("UPDATE media SET verification_result='available' WHERE url LIKE '%/ok'")
            db.execute("UPDATE media SET verification_result='available',checked=? WHERE url LIKE '%/old'",(time.time()-8*86400,))
        handler=object.__new__(app.Handler)
        with patch.object(app,"DB",self.path),patch.object(app,"session_id",return_value="test"),patch.object(handler,"verify_request",return_value=True),patch.object(handler,"response") as response:
            handler.path="/api/media?view=review&review_group=confirmed"
            handler.do_GET()
            items=response.call_args.args[1]["items"]
            self.assertEqual(len(items),1)
            self.assertTrue(items[0]["approval_ready"])
            handler.path="/api/media?view=review&review_group=inspection"
            handler.do_GET()
            items=response.call_args.args[1]["items"]
            self.assertEqual(len(items),2)
            self.assertTrue(all(not r["approval_ready"] for r in items))

    def test_config_limits(self):
        with core.db_open(self.path) as db:
            with self.assertRaises(ValueError): core.save_settings(db,{"interval_min":10})
            cfg=core.save_settings(db,{"interval_min":120,"interval_max":130,"domains":["mega.nz"],"pages":5})
            self.assertEqual(cfg["interval_min"],120)
            self.assertEqual(cfg["interval_max"],130)
            with self.assertRaises(ValueError): core.save_settings(db,{"interval_min":50,"interval_max":30})
            self.assertEqual(cfg["time_range"],"month")
            with self.assertRaises(ValueError): core.save_settings(db,{"domains":["evil.invalid"]})
    def test_random_cooldown_persists_and_resamples(self):
        with core.db_open(self.path) as db:
            self.assertEqual(core.get_settings(db)["interval_min"],30)
            self.assertEqual(core.get_settings(db)["interval_max"],40)
        with patch.object(core.random,"randint",side_effect=[31,39]) as draw,patch.object(core.time,"time",return_value=1000):
            with core.db_open(self.path) as db:
                delay=core.begin_search_attempt(db,35)
                self.assertEqual(delay,31)
                self.assertEqual(core.search_cooldown(db),(1066,31))
        with patch.object(core.time,"time",return_value=1010):
            with core.db_open(self.path) as db: core.finish_search_attempt(db,31)
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            self.assertEqual(core.search_cooldown(db),(1041,31))
        with patch.object(core.random,"randint",return_value=39) as draw,patch.object(core.time,"time",return_value=1041):
            with core.db_open(self.path) as db:
                self.assertEqual(core.begin_search_attempt(db,35),39)
                self.assertEqual(core.search_cooldown(db),(1115,39))
            draw.assert_called_once_with(30,40)
    def test_fixed_interval_migration_keeps_existing_deadline(self):
        with core.db_open(self.path) as db:
            db.execute("DELETE FROM settings WHERE key IN ('interval_min','interval_max','next_search_at','search_delay')")
            db.execute("INSERT INTO settings VALUES('interval','90')")
            db.execute("UPDATE settings SET value='1000' WHERE key='last_search'")
        core.initialize(self.path)
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            cfg=core.get_settings(db)
            self.assertEqual((cfg["interval_min"],cfg["interval_max"]),(30,40))
            self.assertNotIn("interval",cfg)
            self.assertEqual(core.search_cooldown(db),(1090,90))
    def test_new_random_delay_per_query(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":3})
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(app.STOP,"wait",return_value=False),patch.object(core.random,"randint",side_effect=[30,37,40]) as draw,patch.object(core,"guard_search",return_value={"results":[{"url":"https://drive.google.com/file/d/x"}],"unresponsive_engines":[]}):
            app.run_discovery()
            self.assertEqual(draw.call_count,3)
        with core.db_open(self.path) as db:
            messages=[r[0] for r in db.execute("SELECT message FROM activity ORDER BY id")]
            self.assertEqual([m.rsplit(": ",1)[-1] for m in messages if "Próximo intervalo:" in m],["30s.","37s.","40s."])
            self.assertEqual(core.search_cooldown(db)[1],40)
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
            core.guard_search(dict(core.DEFAULTS),"drive.google.com/file/d/",1)
        self.assertEqual(requests[0],"/status")
        params=urllib.parse.parse_qs(urllib.parse.urlsplit(requests[1]).query)
        self.assertEqual(params["q"],["site:https://drive.google.com/file/d/"])
        self.assertEqual(params["time_range"],["month"])
        responses.extend([(200,{"allowed":["bing"],"providers":[]}),(200,{"results":[]})])
        with patch.object(core.http.client,"HTTPConnection",Conn):
            core.guard_search(dict(core.DEFAULTS),"drive.google.com/file/d/|image",2)
        params=urllib.parse.parse_qs(urllib.parse.urlsplit(requests[-1]).query)
        self.assertEqual(params["q"],["site:https://drive.google.com/file/d/ "+core.SEARCH_PROFILES["image"]])
        self.assertEqual(params["pageno"],["2"])
        self.assertEqual(params["time_range"],["month"])

    def test_pixeldrain_metadata_and_preview_without_media_fetch(self):
        url="https://pixeldrain.com/u/abc123"
        payload={"success":True,"id":"abc123","name":"photo.png","size":321,"mime_type":"image/png","thumbnail_href":"/file/abc123/thumbnail","can_download":True}
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,url,"Unknown","unknown",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"metadata_json",return_value=(200,payload)) as api,patch.object(core,"validate_link") as head:
                result=core.validate_approved(db,mid,5)
                api.assert_called_once_with("pixeldrain.com","/api/file/abc123/info",5)
                head.assert_not_called()
            row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
            self.assertEqual((result["state"],row["kind"],row["metadata_size"],row["metadata_mime"]),("available","image",321,"image/png"))
            self.assertEqual(core.preview_url(row),"https://pixeldrain.com/api/file/abc123/thumbnail")
    def test_google_drive_html_without_credentials(self):
        url="https://drive.google.com/file/d/example/view?resourcekey=abc"
        with patch.object(core,"validate_link",return_value=("pending","Página HTML acessível; tipo de mídia não confirmado")),patch.object(core,"read_drive_viewer",return_value=(200,("video.mp4","video"))) as html,patch.object(core,"metadata_json") as api:
            data=core.provider_metadata(url,5)
            html.assert_called_once_with(url,5)
            api.assert_not_called()
            self.assertEqual((data["kind"],data["state"],data["metadata_mime"]),("video","pending",""))
        with patch.object(core,"validate_link",return_value=("pending","HTTP 403; acesso não confirmado")),patch.object(core,"read_drive_viewer") as html:
            self.assertEqual(core.provider_metadata(url,5)["state"],"pending")
            html.assert_not_called()
    def test_html_title_is_a_hint_not_a_blacklist(self):
        html=b'<html><head><title>report.pdf - Google Drive</title><meta property="og:image" content="logo.png"></head><body><img src="photo.jpg"></body></html>'
        self.assertEqual(core.viewer_hints(html),("report.pdf","unknown"))
        self.assertEqual(core.viewer_hints(b'<head><meta property="og:title" content="photo.jpg"><title>Google Drive</title></head>'),("photo.jpg","image"))
        self.assertEqual(core.viewer_hints(b'<head><meta property="og:title" content="film.mp4 - Google Drive"></head>'),("film.mp4","video"))
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://drive.google.com/file/d/test/view","Link","unknown",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"validate_link",return_value=("pending","Página HTML acessível; tipo de mídia não confirmado")) as head,patch.object(core,"read_drive_viewer",return_value=(200,("report.pdf","unknown"))):
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"pending")
                head.assert_called_once()
            self.assertEqual(db.execute("SELECT count(*) FROM non_media").fetchone()[0],0)
    def test_drive_viewer_transport_only_reads_bounded_html(self):
        class Resp:
            status=200
            def __init__(self,typ): self.typ=typ
            def getheader(self,name): return self.typ if name=="Content-Type" else ""
            def read(self,limit): self.limit=limit;return b"<head><title>photo.jpg - Google Drive</title></head>"
        for typ in ("text/html; charset=UTF-8","video/mp4"):
            response=Resp(typ)
            with patch.object(core.http.client,"HTTPSConnection") as conn:
                conn.return_value.getresponse.return_value=response
                status,data=core.read_drive_viewer("https://drive.google.com/file/d/test/view?resourcekey=abc&export=download",5)
                self.assertEqual(status,200)
                args=conn.return_value.request.call_args
                self.assertEqual(args.args[:2],("GET","/file/d/test/view?resourcekey=abc"))
                self.assertNotIn("Cookie",args.kwargs["headers"])
                self.assertNotIn("Authorization",args.kwargs["headers"])
                if typ.startswith("text/html"):
                    self.assertEqual(data,("photo.jpg","image",""))
                    self.assertEqual(response.limit,core.MAX_HTML_BYTES)
                else:
                    self.assertIsNone(data)
                    self.assertFalse(hasattr(response,"limit"))
    def test_pcloud_folder_and_yandex_nonmedia(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://e.pcloud.link/publink/show?code=abc","Link","unknown",True)
            add_catalog_fixture(db,"https://disk.yandex.com/d/example","Link","unknown",True)
            ids=[r[0] for r in db.execute("SELECT id FROM media ORDER BY id")]
            with patch.object(core,"metadata_json",return_value=(200,{"result":0,"metadata":{"isfolder":True,"name":"Folder","contents":[{"name":"do-not-catalog.jpg"}]}})) as api:
                self.assertEqual(core.validate_approved(db,ids[0],5)["state"],"pending")
                api.assert_called_once_with("eapi.pcloud.com","/showpublink?code=abc",5)
            row=db.execute("SELECT * FROM media WHERE id=?",(ids[0],)).fetchone()
            self.assertEqual(row["kind"],"folder")
            self.assertEqual(core.preview_url(row),"")
            with patch.object(core,"metadata_json",return_value=(200,{"type":"file","name":"document.pdf","mime_type":"application/pdf","size":12})) as api:
                self.assertEqual(core.validate_approved(db,ids[1],5)["state"],"nonmedia")
                host,path,timeout=api.call_args.args
                self.assertEqual(host,"cloud-api.yandex.net")
                self.assertIn("fields=name%2Cmime_type%2Csize%2Ctype",path)
                self.assertNotIn("/download",path)
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM non_media").fetchone()[0],1)
    def test_inconclusive_metadata_falls_back_to_head(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://pixeldrain.com/u/example","Link","unknown",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"metadata_json",return_value=(200,{"success":True,"id":"example","mime_type":"application/octet-stream","name":"Unknown"})),patch.object(core,"validate_link",return_value=("available","video/mp4")) as head:
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"available")
                head.assert_called_once()
            row=db.execute("SELECT * FROM media WHERE id=?",(mid,)).fetchone()
            self.assertEqual((row["kind"],row["metadata_mime"],row["metadata_source"]),("video","video/mp4","Pixeldrain + HTTP HEAD"))
    def test_metadata_denial_no_head_fallback(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://pixeldrain.com/u/example","Link","unknown",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            with patch.object(core,"metadata_json",return_value=(429,None)),patch.object(core,"validate_link") as head:
                self.assertEqual(core.validate_approved(db,mid,5)["state"],"pending")
                head.assert_not_called()
            self.assertEqual(db.execute("SELECT count(*) FROM non_media").fetchone()[0],0)
    def test_metadata_transport_limits_and_redirect(self):
        class Resp:
            def __init__(self,status,ctype,body): self.status=status;self.ctype=ctype;self.body=body
            def getheader(self,name): return self.ctype
            def read(self,limit): self.limit=limit;return self.body
        for status,ctype,body in ((302,"application/json",b"{}"),(200,"image/png",b"not read"),(200,"application/json",b"x"*(core.MAX_METADATA_BYTES+1))):
            response=Resp(status,ctype,body)
            with patch.object(core.http.client,"HTTPSConnection") as conn:
                conn.return_value.getresponse.return_value=response
                self.assertEqual(core.metadata_json("pixeldrain.com","/api/file/x/info",5),(status,None))
                conn.return_value.request.assert_called_once()
                conn.return_value.close.assert_called_once()
                if status!=200 or ctype!="application/json": self.assertFalse(hasattr(response,"limit"))
                else: self.assertEqual(response.limit,core.MAX_METADATA_BYTES+1)
    def test_unknown_publication_review_without_network(self):
        row={"url":"https://drive.google.com/file/d/example","title":"Creative Commons collection","content":"Public domain"}
        with core.db_open(self.path) as db,patch.object(core,"metadata_json") as network:
            core.record_results(db,"drive.google.com",[row])
            item=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual((item["kind"],item["state"]),("unknown","awaiting"))
            network.assert_not_called()
    def test_no_download_of_mega(self):
        self.assertEqual(core.validate_link("https://mega.nz/file/x#0123456789abcdefghijk",5)[0],"pending")
    def test_thumbnail_metadata_and_review(self):
        url="https://drive.google.com/file/d/x"
        thumbnail="https://drive.google.com/thumbnail?id=x"
        row={"url":url,"title":"Public gallery video.mp4","content":"Creative Commons","thumbnail":thumbnail}
        with core.db_open(self.path) as db:
            core.record_results(db,"drive.google.com",[row])
            item=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual(item["thumbnail_url"],thumbnail)
            self.assertEqual(core.preview_url(item),"")
            self.assertEqual(core.review(db,item["id"],True,True),0)
            with patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",return_value=("available","video/mp4")):
                self.assertEqual(core.validate_approved(db,item["id"],5)["state"],"review")
            self.assertEqual(core.preview_url(db.execute("SELECT * FROM media").fetchone()),"")
            self.assertEqual(core.review(db,item["id"],True,True),1)
            self.assertEqual(core.preview_url(db.execute("SELECT * FROM media").fetchone()),thumbnail)
        for unsafe in ("https://evil.invalid/thumb.jpg","https://mega.nz/thumb.jpg","http://drive.google.com/thumb.jpg","https://drive.google.com:8443/thumb.jpg","javascript:alert(1)"):
            self.assertEqual(core.normalize_thumbnail(unsafe,url),"")
    def test_preview_fallback_and_manual_thumbnail(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://drive.google.com/public/example.jpg","Photo","image",True)
            add_catalog_fixture(db,"https://drive.google.com/public/example.mp4","Video","video",True)
            rows=db.execute("SELECT * FROM media ORDER BY id").fetchall()
            self.assertEqual(core.preview_url(rows[0]),rows[0]["url"])
            self.assertEqual(core.preview_url(rows[1]),"")
            add_catalog_fixture(db,rows[1]["url"],"Video","video",True,"https://drive.google.com/preview.jpg")
            self.assertEqual(core.preview_url(db.execute("SELECT * FROM media WHERE kind='video'").fetchone()),"https://drive.google.com/preview.jpg")
            with self.assertRaises(ValueError):
                add_catalog_fixture(db,rows[1]["url"],"Video","video",True,"https://evil.invalid/thumb.jpg")
    def test_thumbnail_migration_preserves_existing_links(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://drive.google.com/file/d/x","Photo","image",True)
            db.execute("ALTER TABLE media DROP COLUMN thumbnail_url")
        core.initialize(self.path)
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            row=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual(row["url"],"https://drive.google.com/file/d/x")
            self.assertEqual(row["thumbnail_url"],"")
    def test_engine_warnings_logged_with_page(self):
        entries=[["google","guard: suspended until 2026-12-31 12:07:04Z"],["brave","too many requests"],
                 ["bing","access denied"],["yandex","timeout"],["other","new reason"],["brave","too many requests"]]
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":1})
            run=core.begin_search(db)
            target=db.execute("SELECT * FROM search_targets").fetchone()
            core.save_search_page(db,run["id"],target,{"results":[{"url":"https://drive.google.com/file/d/x"}],"unresponsive_engines":entries},json.loads(run["config"]))
        with patch.object(app,"DB",self.path): event=app.snapshot()["events"][0]
        self.assertIn("5 avisos",event["message"])
        self.assertEqual(event["warnings"],[
            {"engine":"google","reason":"Suspenso pelo Guard","until":"2026-12-31T12:07:04Z"},
            {"engine":"brave","reason":"Limite de requisições"},
            {"engine":"bing","reason":"Acesso negado"},
            {"engine":"yandex","reason":"Tempo limite excedido"},
            {"engine":"other","reason":"new reason"}])
    def test_warning_migration_preserves_activity(self):
        with core.db_open(self.path) as db:
            core.log(db,"search","Registro anterior: 2 avisos.")
            db.execute("ALTER TABLE activity DROP COLUMN warnings_json")
        core.initialize(self.path)
        core.initialize(self.path)
        with patch.object(app,"DB",self.path): event=app.snapshot()["events"][0]
        self.assertEqual(event["message"],"Registro anterior: 2 avisos.")
        self.assertEqual(event["warnings"],[])

    def test_recent_activity_limit(self):
        with core.db_open(self.path) as db:
            for i in range(30): core.log(db,"search",str(i))
        with patch.object(app,"DB",self.path):
            items=app.snapshot()["events"]
        self.assertEqual(len(items),20)
        self.assertEqual([x["message"] for x in items],[str(i) for i in range(29,9,-1)])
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
            messages=[r[0] for r in db.execute("SELECT message FROM activity ORDER BY id")]
            self.assertTrue(any("consultando SearXNG Guard" in m for m in messages))
            self.assertTrue(any("1 resultados" in m for m in messages))
            self.assertEqual(messages[-1],"Rodada concluída.")
        self.assertFalse(app.JOB["running"])
    def test_treatment_per_page_and_resume_after_restart(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com","gofile.io"],"pages":2})
        calls=[]
        def response(cfg,domain,page):
            calls.append((domain,page))
            with core.db_open(self.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],len(calls)-1)
                self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE processed=1").fetchone()[0],len(calls)-1)
            if len(calls)==1: app.STOP.set()
            return {"results":[{"url":f"https://{domain}{page}","title":"Public gallery photo.jpg","content":"Creative Commons"}],"unresponsive_engines":[]}
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search",side_effect=response),patch.object(app.STOP,"wait",return_value=False):
            app.run_discovery()
            with core.db_open(self.path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM search_pages").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT next_page FROM search_targets WHERE domain='drive.google.com/file/d/'").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT phase FROM search_runs").fetchone()[0],"collecting")
                self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],0)
            app.STOP.clear()
            core.initialize(self.path)
            app.recover_search()
            self.assertEqual(len(calls),1) # startup performs no search
            self.assertFalse(app.JOB["running"])
            app.run_discovery()
        self.assertEqual(calls,[("drive.google.com/file/d/",1),("drive.google.com/file/d/",2),("gofile.io/d/",1),("gofile.io/d/",2)])
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT phase FROM search_runs").fetchone()[0],"complete")
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE processed=1 AND payload IS NULL").fetchone()[0],4)
            self.assertEqual(core.search_history(db)[0]["processed"],4)
    def test_processing_error_rolls_back_and_resumes_without_search(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":2})
        row={"url":"https://drive.google.com/file/d/x","title":"Public gallery photo.jpg","content":"Creative Commons"}
        original=core.record_results
        def interrupted(db,domain,rows):
            original(db,domain,rows)
            raise RuntimeError("simulated loss during transaction")
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(app.STOP,"wait",return_value=False):
            with patch.object(core,"guard_search",return_value={"results":[row],"unresponsive_engines":[]}) as search:
                with patch.object(core,"record_results",side_effect=interrupted):
                    app.run_discovery()
                self.assertEqual(search.call_count,1)
            with core.db_open(self.path) as db:
                self.assertEqual(db.execute("SELECT phase FROM search_runs").fetchone()[0],"collecting")
                self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT count(*) FROM seen").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE processed=0 AND payload IS NOT NULL").fetchone()[0],1)
            app.recover_search()
            def next_page(cfg,domain,page):
                self.assertEqual(page,2)
                with core.db_open(self.path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],1)
                return {"results":[row],"unresponsive_engines":[]}
            with patch.object(core,"guard_search",side_effect=next_page) as search:
                app.run_discovery()
                search.assert_called_once()
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE processed=1").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT phase FROM search_runs").fetchone()[0],"complete")
    def test_empty_pages_limit_and_history_retention(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":5,"empty_pages":2})
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(app.STOP,"wait",return_value=False),patch.object(core,"guard_search",return_value={"results":[],"unresponsive_engines":[]}) as search:
            for _ in range(11): app.run_discovery()
            self.assertEqual(search.call_count,22)
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_runs").fetchone()[0],10)
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages").fetchone()[0],20)
            self.assertEqual(db.execute("SELECT done FROM checkpoints").fetchone()[0],1)
    def test_unlimited_search_stops_on_repeated_pages(self):
        with core.db_open(self.path) as db:
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":0,"empty_pages":2})
            self.assertEqual(cfg["pages"],0)
        row={"url":"https://drive.google.com/file/d/x","title":"Public gallery photo.jpg","content":"Creative Commons"}
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(app.STOP,"wait",return_value=False),patch.object(core,"guard_search",return_value={"results":[row],"unresponsive_engines":[]}) as search:
            app.run_discovery()
            self.assertEqual(search.call_count,3)
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages WHERE processed=1").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],1)
    def test_save_page_atomic_on_error(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com"],"pages":2})
            run=core.begin_search(db)
        with self.assertRaises(RuntimeError):
            with core.db_open(self.path) as db:
                target=db.execute("SELECT * FROM search_targets").fetchone()
                core.save_search_page(db,run["id"],target,{"results":[],"unresponsive_engines":[]},json.loads(run["config"]))
                raise RuntimeError("simulated crash before commit")
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT next_page FROM search_targets").fetchone()[0],1)

    def test_validation_worker_skips_blocked_provider_and_keeps_search_clock(self):
        with core.db_open(self.path) as db:
            for url in ("https://drive.google.com/file/d/x","https://drive.google.com/file/d/y","https://pixeldrain.com/u/abc"):
                add_catalog_fixture(db,url,"Link","unknown",True)
            cfg=core.get_settings(db)
            self.assertEqual(cfg["validation_block_hours"],24)
        clock=[100000.0]
        calls=[]
        def probe(url,timeout):
            calls.append(url)
            if "drive.google.com" in url: return "pending","HTTP 403; acesso não confirmado"
            return "available","image/png"
        def wait(seconds):
            clock[0]+=seconds+0.1
            return False
        app.VALIDATION_STOP.clear()
        app.set_validation_job(running=True,checked=0)
        with patch.object(app,"DB",self.path),patch.object(core,"provider_metadata",return_value=None),patch.object(core,"validate_link",side_effect=probe),patch.object(core.time,"time",side_effect=lambda:clock[0]),patch.object(app.VALIDATION_STOP,"wait",side_effect=wait),patch.object(core.random,"randint",return_value=35):
            app.run_validation()
            self.assertEqual(len(calls),2)
            self.assertIn("drive.google.com/file/d/x",calls[0])
            self.assertIn("pixeldrain.com",calls[1])
            self.assertFalse(app.VALIDATION_JOB["running"])
            self.assertEqual(app.VALIDATION_JOB["checked"],2)
            with core.db_open(self.path) as db:
                self.assertTrue(core.validation_block(db,"Google Drive"))
                self.assertEqual(core.search_cooldown(db),(0,0))
                self.assertEqual(core.validation_deadline(db)[1],35)
                self.assertIsNone(core.next_validation_item(db,cfg))
            core.initialize(self.path)
            with core.db_open(self.path) as db: self.assertTrue(core.validation_block(db,"Google Drive"))
    def test_validation_retry_after_and_manual_block(self):
        with core.db_open(self.path) as db:
            add_catalog_fixture(db,"https://pixeldrain.com/u/x","Link","unknown",True)
            mid=db.execute("SELECT id FROM media").fetchone()[0]
            cfg=core.get_settings(db)
            with patch.object(core.time,"time",return_value=100000):
                until=core.record_validation_block(db,"Pixeldrain",{"detail":"HTTP 429; Retry-After: 7200s"},cfg)
            self.assertEqual(until,107200)
        with patch.object(app,"DB",self.path),patch.object(core.time,"time",return_value=100001),patch.object(core,"validate_approved") as probe:
            with self.assertRaises(ValueError): app.validate_one(mid)
            probe.assert_not_called()
        with core.db_open(self.path) as db:
            self.assertIsNone(core.next_validation_item(db,cfg,now=107199))
            self.assertIsNotNone(core.next_validation_item(db,cfg,now=107201))
    def test_six_hour_schedule_persists_and_skips_overlap(self):
        now=time.time()
        with core.db_open(self.path) as db:
            cfg=core.get_settings(db)
            self.assertTrue(cfg["auto_search"])
            self.assertEqual(cfg["auto_hours"],6)
            self.assertAlmostEqual(cfg["next_auto_at"],now,delta=2)
            db.execute("UPDATE settings SET value=? WHERE key='next_auto_at'",(json.dumps(now-1),))
        with patch.object(app,"DB",self.path),patch.object(app,"JOB",{"running":False}),patch.object(app,"start_validation") as validation,patch.object(app.threading,"Thread") as threads:
            self.assertTrue(app.start_cycle(automatic=True,now=now))
            threads.return_value.start.assert_called_once()
            validation.assert_called_once()
            self.assertFalse(app.start_cycle(automatic=True,now=now+10))
            # A due tick with an existing job must not make a second worker.
            self.assertFalse(app.start_cycle(automatic=True,now=now+21600))
            self.assertEqual(threads.call_count,1)
            core.initialize(self.path)
            with core.db_open(self.path) as db:
                self.assertEqual(core.get_settings(db)["next_auto_at"],now+2*21600)
                core.save_settings(db,{"auto_search":False})
            app.JOB["running"]=False
            self.assertFalse(app.start_cycle(automatic=True,now=now+3*21600))
            self.assertEqual(threads.call_count,1)
            self.assertTrue(app.start_cycle(automatic=False,now=now+3*21600))

    def test_profiles_independent_pagination(self):
        with core.db_open(self.path) as db:
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"search_profiles":["image","video"],"profile_pages":1,"pages":2})
            run=core.begin_search(db)
            self.assertEqual(core.search_targets(cfg),["drive.google.com/file/d/","drive.google.com/file/d/|image","drive.google.com/file/d/|video"])
            target=core.next_search_target(db,run["id"],cfg)
            core.save_search_page(db,run["id"],target,{"results":[{"url":"https://drive.google.com/file/d/a","title":"IMG_123.jpg"}]},cfg)
            target=core.next_search_target(db,run["id"],cfg)
            self.assertEqual(target["next_page"],2)
            core.save_search_page(db,run["id"],target,{"results":[{"url":"https://drive.google.com/file/d/b","title":"video.mp4"}]},cfg)
            for profile in ("image","video"):
                target=core.next_search_target(db,run["id"],cfg)
                self.assertEqual((core.split_target(target["domain"])[1],target["next_page"]),(profile,1))
                core.save_search_page(db,run["id"],target,{"results":[{"url":"https://drive.google.com/file/d/c","title":"Screenshot.png"}]},cfg)
            self.assertIsNone(core.next_search_target(db,run["id"],cfg))
            while core.process_search_page(db,run["id"]): pass
            self.assertEqual(db.execute("SELECT count(*) FROM media").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT category FROM media WHERE title='Screenshot.png'").fetchone()[0],"screenshot")

    def test_category_classification_and_metadata_priority(self):
        examples=[("IMG_1234.HEIC","photo"),("Screenshot_2026.png","screenshot"),("Vector.svg","illustration"),("Loop.gif","animation"),("Screen recording.mov","recording"),("Trailer.webm","clip"),("Manual.pdf","document")]
        # Underscores are normal separators in camera and screenshot filenames.
        for title,category in examples:
            with self.subTest(title=title):
                self.assertEqual(core.classification(title)["category"],category)
        self.assertEqual(core.classification("Unknown","",snippet="example video.mp4")["kind"],"video")
        info=core.classification("misleading video.mp4",name="Screenshot.png",mime="image/png")
        self.assertEqual((info["kind"],info["category"],info["file_format"],info["classification_source"]),("image","screenshot","png","MIME"))
        with core.db_open(self.path) as db:
            row={"url":"https://drive.google.com/file/d/z","title":"Unknown"}
            core.record_results(db,"drive.google.com",[row])
            core.record_results(db,"drive.google.com",[{**row,"content":"example video.mp4"}])
            item=db.execute("SELECT * FROM media").fetchone()
            self.assertEqual((item["category"],item["state"],item["access_authorized"]),("video","triage",0))

    def test_deferred_target_resumes_same_page_next_cycle(self):
        with core.db_open(self.path) as db:
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":15})
            run=core.begin_search(db);rid=run["id"]
            target=core.next_search_target(db,rid,cfg)
            core.save_search_page(db,rid,target,{"results":[{"url":"https://drive.google.com/file/d/x"}]},cfg)
            for i in range(3):
                target=core.next_search_target(db,rid,cfg,now=time.time()+3600)
                self.assertEqual(target["next_page"],2)
                retry=core.defer_search_target(db,rid,target,"Resposta inconclusiva")
            self.assertIsNone(retry)
            self.assertIsNone(core.pending_search_retry(db,rid))
            while core.process_search_page(db,rid): pass
            core.finish_search(db,rid)
            self.assertEqual(core.search_history(db)[0]["domains_deferred"],1)
            self.assertEqual(core.search_history(db)[0]["domains_done"],0)
            run=core.begin_search(db)
            target=core.next_search_target(db,run["id"],cfg)
            self.assertEqual((target["next_page"],target["failures"]),(2,0))

    def test_quality_counts_and_irrelevant_pagination(self):
        with core.db_open(self.path) as db:
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":15,"empty_pages":2})
            rid=core.begin_search(db)["id"]
            t=core.next_search_target(db,rid,cfg)
            data={"results":[{"url":"https://drive.google.com/file/d/x","title":"photo.jpg","engines":["bing","yandex"],"engine":"bing"},{"url":"https://drive.google.com/drive/my-drive","engine":"bing"}],"unresponsive_engines":[["google","timeout"]]}
            core.save_search_page(db,rid,t,data,cfg)
            self.assertTrue(core.process_search_page(db,rid))
            quality=core.discovery_quality(db)
            engines={r["engine"]:r for r in quality["engines"]}
            self.assertEqual((engines["bing"]["hits"],engines["bing"]["relevant"]),(2,1))
            self.assertEqual(engines["yandex"]["hits"],1)
            self.assertEqual(engines["google"]["warnings"],1)
            self.assertEqual((quality["providers"][0]["raw"],quality["providers"][0]["triage"]),(2,1))
            for url in ("https://other.invalid/one","https://other.invalid/two"):
                t=core.next_search_target(db,rid,cfg)
                core.save_search_page(db,rid,t,{"results":[{"url":url}]},cfg)
            self.assertIsNone(core.next_search_target(db,rid,cfg))

    def test_retry_selects_only_guard_eligible_engines(self):
        info={"allowed":["bing","google","yandex","mwmbl","brave"],"interval_seconds":15,"providers":[{"name":"google","blocked_until":200},{"name":"yandex","last_start":96}]}
        cfg={"engines":[{"name":name,"enabled":name!="mwmbl","categories":["images"] if name=="brave" else ["general"]} for name in info["allowed"]]+[{"name":"unapproved","enabled":True,"categories":["general"]}]}
        self.assertEqual(core.available_guard_engines(info,cfg,now=100),["bing"])
        requests=[]
        responses=[info,cfg,{"results":[]}]
        class Response:
            status=200
            def read(self,n):return json.dumps(responses.pop(0)).encode()
        class Connection:
            def __init__(self,*args,**kwargs): pass
            def request(self,method,path): requests.append(path)
            def getresponse(self):return Response()
            def close(self): pass
        with patch.object(core.http.client,"HTTPConnection",Connection),patch.object(core.time,"time",return_value=100):
            core.guard_search(dict(core.DEFAULTS,_retry_available_engines=True),"drive.google.com/file/d/",1)
        self.assertEqual(requests[:2],["/status","/config"])
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(requests[2]).query)["engines"],["bing"])

    def test_share_viewer_metadata_without_downloading_media(self):
        url="https://www.dropbox.com/scl/fi/example/video.mp4?rlkey=abc&dl=1"
        with patch.object(core,"validate_link",return_value=("pending","Página HTML acessível; tipo de mídia não confirmado")),patch.object(core,"read_share_viewer",return_value=(200,("video.mp4","video","https://www.dropbox.com/preview/example"))) as html:
            data=core.provider_metadata(url,5)
            self.assertEqual((data["state"],data["kind"],data["metadata_mime"]),("pending","video",""))
            self.assertEqual(data["thumbnail"],"https://www.dropbox.com/preview/example")
            html.assert_called_once_with(url,5)
        class Response:
            status=200
            def getheader(self,key):return "video/mp4" if key=="Content-Type" else None
            def read(self,n):raise AssertionError("Media must not be read")
        with patch.object(core.http.client,"HTTPSConnection") as conn:
            conn.return_value.getresponse.return_value=Response()
            self.assertEqual(core.read_share_viewer(url,5),(200,None))
            path=conn.return_value.request.call_args.args[1]
            self.assertEqual(path,"/scl/fi/example/video.mp4?rlkey=abc")

    def test_six_hour_migration_only_once(self):
        with core.db_open(self.path) as db:
            db.execute("DELETE FROM settings WHERE key='six_hour_cycle_v1'")
            db.execute("UPDATE settings SET value='24' WHERE key='auto_hours'")
            db.execute("UPDATE settings SET value='false' WHERE key='auto_search'")
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            cfg=core.get_settings(db)
            self.assertEqual((cfg["auto_hours"],cfg["auto_search"]),(6,True))
            self.assertLessEqual(cfg["next_auto_at"],time.time())
            core.save_settings(db,{"auto_search":False,"auto_hours":12})
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            cfg=core.get_settings(db)
            self.assertEqual((cfg["auto_hours"],cfg["auto_search"]),(12,False))

    def test_guard_hold_preserves_all_positions_without_search(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com","gofile.io"],"pages":15})
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(app.STOP,"wait",return_value=False),patch.object(core,"guard_search",return_value={"results":[],"unresponsive_engines":[["guard","safety hold"]],"guard_hold_until":time.time()+60}) as query:
            app.run_discovery()
            query.assert_called_once()
        with core.db_open(self.path) as db:
            self.assertEqual(core.search_history(db)[0]["domains_deferred"],2)
            self.assertEqual(db.execute("SELECT count(*) FROM checkpoints WHERE resume_next=1 AND page=1").fetchone()[0],2)

    def test_unavailable_engines_preserve_checkpoint(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com","gofile.io"],"pages":1})
        calls=[]
        def response(cfg,domain,page):
            calls.append((domain,page))
            if domain.startswith("drive"):
                return {"results":[],"unresponsive_engines":[["guard","busy"]]}
            app.STOP.set()
            return {"results":[{"url":"https://gofile.io/d/example","title":"Photo.jpg"}],"unresponsive_engines":[["google","timeout"]]}
        app.STOP.clear()
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search",side_effect=response),patch.object(app.STOP,"wait",return_value=False):
            app.run_discovery()
        app.STOP.clear()
        self.assertEqual(calls,[("drive.google.com/file/d/",1),("gofile.io/d/",1)])
        core.initialize(self.path)
        with core.db_open(self.path) as db:
            targets=db.execute("SELECT * FROM search_targets ORDER BY seq").fetchall()
            first,second=targets
            self.assertEqual((first["next_page"],first["failures"],first["done"]),(1,1,0))
            self.assertGreater(first["retry_at"],time.time())
            self.assertEqual((second["next_page"],second["done"]),(2,1))
            self.assertIsNone(core.next_search_target(db,first["run_id"],core.get_settings(db),now=first["retry_at"]-1))
            self.assertEqual(core.pending_search_retry(db,first["run_id"]),first["retry_at"])
            retry=core.next_search_target(db,first["run_id"],core.get_settings(db),now=first["retry_at"])
            self.assertEqual(retry["next_page"],1)
            core.save_search_page(db,first["run_id"],retry,{"results":[]},core.get_settings(db))
            self.assertIsNone(core.pending_search_retry(db,first["run_id"]))
            self.assertEqual(db.execute("SELECT failures FROM search_targets WHERE domain LIKE 'drive%'").fetchone()[0],0)
            event=db.execute("SELECT warnings_json FROM activity WHERE kind='warning' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(json.loads(event[0]),[{"engine":"guard","reason":"Ocupado"}])

    def test_guard_transport_failure_does_not_end_discovery(self):
        with core.db_open(self.path) as db:
            core.save_settings(db,{"domains":["drive.google.com","gofile.io"],"pages":1})
        app.STOP.clear()
        calls=[]
        def response(cfg,domain,page):
            calls.append((domain,page))
            if domain.startswith("drive"): raise TimeoutError()
            app.STOP.set()
            return {"results":[],"unresponsive_engines":[]}
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search",side_effect=response),patch.object(app.STOP,"wait",return_value=False):
            app.run_discovery()
        app.STOP.clear()
        self.assertEqual(calls,[("drive.google.com/file/d/",1),("gofile.io/d/",1)])
        with core.db_open(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT last_error FROM search_targets WHERE domain LIKE 'drive%'").fetchone()[0],"Guard indisponível")

    def test_all_search_targets_deferred_wait_without_query(self):
        with core.db_open(self.path) as db:
            cfg=core.save_settings(db,{"domains":["drive.google.com"],"pages":1})
            run=core.begin_search(db)
            target=core.next_search_target(db,run["id"],cfg)
            core.defer_search_target(db,run["id"],target,"Guard indisponível")
        app.STOP.clear()
        def pause(wait):
            self.assertGreater(wait,0)
            app.STOP.set()
            return True
        with patch.object(app,"DB",self.path),patch.object(core,"guard_search") as query,patch.object(app.STOP,"wait",side_effect=pause):
            app.run_discovery()
            query.assert_not_called()
        app.STOP.clear()
        with core.db_open(self.path) as db:
            self.assertEqual(core.active_search(db)["phase"],"collecting")
            self.assertEqual(db.execute("SELECT count(*) FROM search_pages").fetchone()[0],0)

if __name__=="__main__": unittest.main(verbosity=2)
