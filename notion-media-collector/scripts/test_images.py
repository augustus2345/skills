#!/usr/bin/env python3
"""Offline integration checks; all HTTP traffic stays on a temporary local server."""

from email import policy
from email.parser import BytesParser
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from prepare_image import Image, prepare_image, read_limited
from upload_image import build_request, upload_image


class Handler(BaseHTTPRequestHandler):
    requests = []
    poster = b""

    def log_message(self, *args):
        pass

    def do_GET(self):
        data = self.poster if self.path == "/poster" else b"<html>verify you are human</html>"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append((self.path, self.headers, body))
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "/upload")
            self.end_headers()
            return
        self.send_response(403 if self.path == "/error" else 200)
        self.end_headers()
        payload = {"object": "file_upload", "id": "local-test-upload", "status": "uploaded"}
        if self.path == "/pending":
            payload["status"] = "pending"
        if self.path == "/invalid":
            self.wfile.write(b"<html>not JSON</html>")
        else:
            # Verify secrets in a connector response never reach script output.
            payload.update(upload_url="https://upload.invalid/?token=secret", upload_token="secret")
            self.wfile.write(json.dumps(payload).encode())


class MediaImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        poster = io.BytesIO()
        Image.new("RGB", (300, 450), "navy").save(poster, "PNG")
        Handler.poster = poster.getvalue()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.poster = self.root / "poster.png"
        self.poster.write_bytes(Handler.poster)
        Handler.requests.clear()

    def preparation(self, route="/upload", headers=None):
        return {"upload_url": self.base_url + route,
                "upload_headers": headers or {"X-Upload-Test": "required-value"}}

    def test_download_and_normalize_mislabeled_image(self):
        target = self.root / "normalized.jpg"
        result = prepare_image(self.base_url + "/poster", target)
        self.assertEqual((result["width"], result["height"]), (300, 450))
        self.assertEqual(result["content_type"], "image/jpeg")
        self.assertEqual(result["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        with Image.open(target) as image:
            self.assertEqual(image.format, "JPEG")

    def test_reject_html_despite_successful_http(self):
        target = self.root / "invalid.jpg"
        with self.assertRaisesRegex(ValueError, "不是可识别的图片"):
            prepare_image(self.base_url + "/html", target)
        self.assertFalse(target.exists())

    def test_minimum_size_and_byte_limit(self):
        tiny = self.root / "tiny.png"
        Image.new("RGB", (20, 30)).save(tiny)
        with self.assertRaisesRegex(ValueError, "最短边"):
            prepare_image(tiny, self.root / "out.png")
        with self.assertRaisesRegex(ValueError, "上限"):
            read_limited(io.BytesIO(b"12345678"), limit=7)

    def test_exif_orientation_and_metadata_removal(self):
        source = self.root / "exif.jpg"
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = "private description"
        Image.new("RGB", (300, 400)).save(source, exif=exif)
        target = self.root / "clean.jpg"
        result = prepare_image(source, target)
        self.assertEqual((result["width"], result["height"]), (400, 300))
        with Image.open(target) as image:
            self.assertFalse(image.getexif())

    def test_transparency_preserved_for_png_white_for_jpeg(self):
        source = self.root / "alpha.png"
        Image.new("RGBA", (300, 450), (255, 0, 0, 0)).save(source)
        png = self.root / "clean.png"
        jpeg = self.root / "clean.jpg"
        prepare_image(source, png)
        prepare_image(source, jpeg)
        with Image.open(png) as image:
            self.assertEqual(image.getpixel((0, 0))[3], 0)
        with Image.open(jpeg) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))

    def test_existing_output_and_animation_rejected(self):
        with self.assertRaisesRegex(ValueError, "已存在"):
            prepare_image(self.poster, self.poster)
        source = self.root / "animated.gif"
        Image.new("RGB", (300, 450), "red").save(
            source, save_all=True, append_images=[Image.new("RGB", (300, 450), "blue")])
        with self.assertRaisesRegex(ValueError, "多帧"):
            prepare_image(source, self.root / "still.png")

    def test_single_multipart_post_preserves_file_and_headers(self):
        result = upload_image(self.poster, self.preparation(), allow_loopback=True)
        self.assertEqual(len(Handler.requests), 1)
        _, headers, body = Handler.requests[0]
        self.assertEqual(headers["X-Upload-Test"], "required-value")
        message = BytesParser(policy=policy.default).parsebytes(
            f'Content-Type: {headers["Content-Type"]}\r\nMIME-Version: 1.0\r\n\r\n'.encode() + body)
        parts = list(message.iter_parts())
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].get_param("name", header="content-disposition"), "file")
        self.assertEqual(parts[0].get_filename(), "poster.png")
        self.assertEqual(parts[0].get_payload(decode=True), Handler.poster)
        self.assertEqual(parts[0].get_content_type(), "image/png")
        self.assertEqual(result["response"]["id"], "local-test-upload")
        self.assertNotIn("secret", json.dumps(result))

    def test_supplied_multipart_boundary_preserved(self):
        headers = {"Content-Type": "multipart/form-data; boundary=from-connector", "X-Upload-Test": "required-value"}
        upload_image(self.poster, self.preparation(headers=headers), allow_loopback=True)
        _, sent_headers, body = Handler.requests[0]
        self.assertEqual(sent_headers["Content-Type"], headers["Content-Type"])
        self.assertTrue(body.startswith(b"--from-connector\r\n"))

    def test_http_failure_and_redirect_never_retried(self):
        for route in ["/error", "/redirect"]:
            with self.subTest(route=route):
                Handler.requests.clear()
                with self.assertRaisesRegex(RuntimeError, "HTTP"):
                    upload_image(self.poster, self.preparation(route), allow_loopback=True)
                self.assertEqual(len(Handler.requests), 1)
                self.assertEqual(Handler.requests[0][0], route)

    def test_http_200_pending_or_invalid_json_not_success(self):
        for route in ["/pending", "/invalid"]:
            with self.subTest(route=route):
                Handler.requests.clear()
                with self.assertRaises(RuntimeError):
                    upload_image(self.poster, self.preparation(route), allow_loopback=True)
                self.assertEqual(len(Handler.requests), 1)

    def test_upload_preflight_rejects_mismatch_and_bad_headers(self):
        mislabeled = self.root / "not-really-jpeg.jpg"
        mislabeled.write_bytes(Handler.poster)
        with self.assertRaisesRegex(ValueError, "格式不符"):
            build_request(mislabeled, self.preparation(), allow_loopback=True)
        for headers in [{"X-Test": "value\r\ninjected: no"}, {"Content-Type": "application/json"}]:
            with self.assertRaises(ValueError):
                build_request(self.poster, self.preparation(headers=headers), allow_loopback=True)
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            upload_image(self.poster, self.preparation())
        self.assertEqual(Handler.requests, [])

    def test_prepare_cli_returns_machine_readable_result(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("prepare_image.py")), str(self.poster),
             "--output", str(self.root / "cli.webp")], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["content_type"], "image/webp")


if __name__ == "__main__":
    unittest.main(verbosity=2)
