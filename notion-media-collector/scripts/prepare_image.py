#!/usr/bin/env python3
"""Download/validate a poster and produce a local uploadable image; never writes Notion."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request
import warnings

try:
    from PIL import Image, ImageOps, UnidentifiedImageError
except ImportError:
    raise SystemExit("需要 Pillow；请在临时虚拟环境安装后使用该环境的 Python。")

MAX_BYTES = 20 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000
FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
MIMES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def read_limited(stream, limit=MAX_BYTES):
    data = stream.read(limit + 1)
    if not data:
        raise ValueError("图片为空")
    if len(data) > limit:
        raise ValueError("图片超过字节数上限")
    return data


def read_source(source, referer=None):
    parsed = urllib.parse.urlsplit(source)
    if parsed.scheme in {"http", "https"}:
        if not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("图片 URL 无效或包含不支持的凭据")
        headers = {"User-Agent": "Mozilla/5.0 (compatible; NotionMediaCollector/1.0)"}
        if referer:
            if "\r" in referer or "\n" in referer:
                raise ValueError("Referer 无效")
            headers["Referer"] = referer
        request = urllib.request.Request(source, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return read_limited(response)
    if parsed.scheme and "://" in source:
        raise ValueError("仅支持 HTTP(S) 图片地址或本地文件")
    with Path(source).expanduser().open("rb") as source_file:
        return read_limited(source_file)


def prepare_image(source, output, *, referer=None, min_short_edge=200):
    output = Path(output).expanduser().resolve()
    image_format = FORMATS.get(output.suffix.lower())
    if not image_format:
        raise ValueError("输出扩展名仅支持 .jpg、.jpeg、.png、.webp")
    if min_short_edge < 1:
        raise ValueError("最短边必须为正整数")
    if output.exists():
        raise ValueError("输出文件已存在；请选用新的路径")
    data = read_source(str(source), referer)
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("请使用静态海报，不支持多帧图片")
                image.load()
                corrected = ImageOps.exif_transpose(image)
                if min(corrected.size) < min_short_edge:
                    raise ValueError("图片最短边小于要求，请寻找更清晰的原图")
                has_alpha = "A" in corrected.getbands() or "transparency" in corrected.info
                mode = "RGBA" if has_alpha else "RGB"
                converted = corrected.convert(mode)
                # Rebuild pixels to remove EXIF, ICC and other inherited metadata.
                clean = Image.new(mode, converted.size)
                clean.paste(converted)
                if image_format == "JPEG" and has_alpha:
                    background = Image.new("RGB", clean.size, "white")
                    background.paste(clean, mask=clean.getchannel("A"))
                    clean = background
                encoded = io.BytesIO()
                options = {"quality": 92} if image_format in {"JPEG", "WEBP"} else {}
                clean.save(encoded, format=image_format, **options)
                width, height = clean.size
        except UnidentifiedImageError:
            raise ValueError("响应内容不是可识别的图片，可能是网页或验证页面") from None
    payload = encoded.getvalue()
    if len(payload) > MAX_BYTES:
        raise ValueError("转换后的图片超过 20 MiB，请选择较小的原图")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as target:
        target.write(payload)
    return {
        "path": str(output), "filename": output.name, "width": width, "height": height,
        "orientation": "landscape" if width > height else "portrait" if height > width else "square",
        "format": image_format, "content_type": MIMES[image_format],
        "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="实际图片 HTTP(S) URL 或本地文件")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--referer")
    parser.add_argument("--min-short-edge", type=int, default=200)
    args = parser.parse_args()
    try:
        result = prepare_image(args.source, args.output, referer=args.referer,
                               min_short_edge=args.min_short_edge)
    except urllib.error.HTTPError as error:
        result = {"error": f"图片下载失败，HTTP {error.code}；请核对来源或换源"}
    except (urllib.error.URLError, TimeoutError):
        result = {"error": "图片下载超时或连接失败；请核对来源或换源"}
    except (ValueError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        result = {"error": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
