#!/usr/bin/env python3
"""Send one multipart POST to a connector-prepared upload URL; attachment is a separate step."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.message import Message

from prepare_image import FORMATS, Image, MAX_BYTES, MIMES, read_limited


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def redact_credentials(value):
    if isinstance(value, dict):
        return {key: "[redacted]" if key.lower() in {"upload_url", "upload_headers", "authorization"}
                or "token" in key.lower() else redact_credentials(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact_credentials(item) for item in value]
    if isinstance(value, str) and re.search(r"[?&](?:x-amz-|token=|signature=)", value, re.I):
        return "[redacted signed URL]"
    return value


def build_request(path, prepared, *, allow_loopback=False):
    url = prepared.get("upload_url", "")
    parsed = urllib.parse.urlsplit(url)
    loopback = allow_loopback and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if (parsed.scheme != "https" and not loopback) or not parsed.hostname:
        raise ValueError("上传必须使用准备工具返回的 HTTPS URL")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("上传 URL 格式无效")
    headers = prepared.get("upload_headers")
    if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
        raise ValueError("upload_headers 必须为准备工具返回的字符串字典")
    if any("\r" in k + v or "\n" in k + v for k, v in headers.items()):
        raise ValueError("上传 headers 包含无效换行")
    headers = dict(headers)
    lowered = {key.lower(): value for key, value in headers.items()}
    if len(lowered) != len(headers):
        raise ValueError("上传 headers 包含重复名称")
    boundary = "media-" + uuid.uuid4().hex
    if "content-type" in lowered:
        content_type = Message()
        content_type["content-type"] = lowered["content-type"]
        supplied_boundary = content_type.get_param("boundary")
        if content_type.get_content_type() != "multipart/form-data" or not supplied_boundary:
            raise ValueError("准备 headers 的 Content-Type 必须含 multipart boundary")
        if not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", supplied_boundary):
            raise ValueError("准备 headers 的 multipart boundary 无效")
        boundary = supplied_boundary
    else:
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    path = Path(path)
    if any(char in path.name for char in '\r\n"\\'):
        raise ValueError("上传文件名含不支持的字符")
    with path.open("rb") as source:
        data = read_limited(source)
    with Image.open(io.BytesIO(data)) as image:
        actual_format = image.format
        image.verify()
    if actual_format not in MIMES or FORMATS.get(path.suffix.lower()) != actual_format:
        raise ValueError("文件扩展名与图片格式不符；请先运行 prepare_image.py")
    prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
              f'filename="{path.name}"\r\nContent-Type: {MIMES[actual_format]}\r\n\r\n').encode("utf-8")
    body = prefix + data + f"\r\n--{boundary}--\r\n".encode("ascii")
    if "content-length" in lowered and lowered["content-length"] != str(len(body)):
        raise ValueError("准备 headers 的 Content-Length 与实际请求不符")
    return urllib.request.Request(url, data=body, headers=headers, method="POST"), data


def upload_image(path, prepared, *, timeout=30, allow_loopback=False):
    request, data = build_request(path, prepared, allow_loopback=allow_loopback)
    # No retries or redirects: the prepared URL is short-lived and single-use.
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = json.loads(read_limited(response, limit=1024 * 1024))
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"上传返回 HTTP {error.code}；未重试，请核验上传状态") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeError("上传连接失败或超时；请求可能已送达，核验状态后再恢复") from None
    except (ValueError, UnicodeError):
        raise RuntimeError("上传响应无法解析；请求已发送，请核验上传状态") from None
    if not isinstance(payload, dict):
        raise RuntimeError("上传响应不是对象；请核验上传状态")
    if (payload.get("isError") or payload.get("error") or payload.get("object") == "error"
            or payload.get("status") in {"failed", "expired", "pending", "error"}):
        raise RuntimeError("上传响应未确认成功；未重试，请核验上传状态")
    return {"filename": Path(path).name, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "response": redact_credentials(payload)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--prepare-json", type=Path, help="默认从 stdin 读取准备工具的 upload_url 和 upload_headers")
    args = parser.parse_args()
    try:
        if args.prepare_json:
            with args.prepare_json.open(encoding="utf-8") as source:
                prepared = json.load(source)
        else:
            prepared = json.load(sys.stdin)
        if not isinstance(prepared, dict):
            raise ValueError("准备响应必须为 JSON 对象")
        result = upload_image(args.image, prepared)
    except (ValueError, OSError, RuntimeError, Image.DecompressionBombError) as error:
        result = {"error": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
