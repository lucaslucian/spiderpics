import asyncio
import socket
import unittest
from unittest.mock import patch
import egress
import worker

class ViewerTests(unittest.TestCase):
    def test_domains_and_public_address_pinning(self):
        for host in ("drive.google.com","lh3.googleusercontent.com","mega.nz","www.dropbox.com"):
            self.assertTrue(egress.allowed_host(host))
        for host in ("localhost","127.0.0.1","drive.google.com.invalid","example.com"):
            self.assertFalse(egress.allowed_host(host))
        for ip in ("127.0.0.1","10.0.0.7","169.254.169.254","192.168.0.3","100.64.0.1"):
            with patch.object(egress.socket,"getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",(ip,443))]):
                with self.assertRaises(ValueError): egress.public_destination("drive.google.com:443")
        with patch.object(egress.socket,"getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",("8.8.8.8",443))]):
            self.assertEqual(egress.public_destination("drive.google.com:443"),"8.8.8.8")
            for authority in ("drive.google.com:80","drive.google.com:444","example.com:443"):
                with self.assertRaises(ValueError): egress.public_destination(authority)
    def test_no_arbitrary_navigation_or_input(self):
        hosts=["drive.google.com"]
        self.assertTrue(worker.valid_url("https://drive.google.com/file/d/example",hosts))
        for url in ("http://drive.google.com","https://drive.google.com.evil.invalid","https://accounts.google.com","https://drive.google.com:444","https://u@drive.google.com"):
            self.assertFalse(worker.valid_url(url,hosts))
        self.assertEqual(worker.validate_action({"action":"click","x":1,"y":1}),("click",worker.WIDTH-1,worker.HEIGHT-1))
        self.assertEqual(worker.validate_action({"action":"scroll","delta":600}),("scroll",600))
        for data in ({"action":"navigate","url":"https://example.com"},{"action":"click","x":-1,"y":1},{"action":"scroll","delta":900000},{"action":"key","key":"Control+l"},{"action":"type","text":"secret"}):
            with self.assertRaises(ValueError): worker.validate_action(data)
    def test_invalid_start_does_not_launch(self):
        with patch.object(worker,"async_playwright") as launch:
            response=asyncio.run(worker.start({"owner":"a"*64,"item":1,"hosts":["drive.google.com"],"url":"https://example.com"}))
            self.assertEqual(response.status,400)
            launch.assert_not_called()

if __name__=="__main__": unittest.main()
