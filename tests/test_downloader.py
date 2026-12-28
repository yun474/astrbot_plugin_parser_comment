from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("aiohttp")
pytest.importorskip("aiofiles")
pytest.importorskip("yt_dlp")

from aiohttp import web
from aiohttp.test_utils import TestServer
from stubs import install_stubs


@pytest.fixture
def download_module(monkeypatch: pytest.MonkeyPatch):
    logs = install_stubs(monkeypatch)
    module = importlib.import_module("core.download")
    exception = importlib.import_module("core.exception")
    return module, exception, logs


def make_app(hits: dict[str, int]):
    payload = b"x" * 2048

    async def handler(request: web.Request):
        name = request.match_info["name"]
        hits[name] = hits.get(name, 0) + 1
        if name == "ok":
            return web.Response(body=payload)
        if name == "slow":
            await asyncio.sleep(0.5)
            return web.Response(body=payload)
        if name == "stream" and hits[name] == 1:
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(payload)
            await asyncio.sleep(0.5)
            return response
        if name == "stream":
            return web.Response(body=payload)
        if name == "edgeone":
            # 模拟 cosov 镜像的 EdgeOne 策略：不带 Range 的整文件请求返回 567
            if request.headers.get("Range") != "bytes=0-":
                return web.Response(status=567)
            return web.Response(
                status=206,
                body=payload,
                headers={"Content-Range": f"bytes 0-{len(payload) - 1}/{len(payload)}"},
            )
        if name == "zero":
            return web.Response(body=b"")
        if name == "big":
            return web.Response(body=b"x" * (2 * 1024 * 1024))
        if name == "html":
            return web.Response(
                text="<html>Please wait...</html>", content_type="text/html"
            )
        return web.Response(status=int(name))

    app = web.Application()
    app.router.add_get("/{name}", handler)
    return app


def run(download_module, tmp_path, scenario):
    module, _, _ = download_module
    hits: dict[str, int] = {}

    async def main():
        server = TestServer(make_app(hits))
        await server.start_server()
        cfg = SimpleNamespace(
            max_size=1024 * 1024,
            download_timeout=10,
            download_retry_times=1,
            cache_dir=tmp_path,
        )
        downloader = module.Downloader(cfg)
        try:
            return await scenario(downloader, str(server.make_url("")).rstrip("/"))
        finally:
            await downloader.close()
            await server.close()

    result = asyncio.run(main())
    return result, hits


def test_backup_url_used_after_primary_fails(download_module, tmp_path):
    async def scenario(downloader, base):
        return await downloader.download_img(
            f"{base}/403", img_name="a.bin", backup_urls=[f"{base}/ok"]
        )

    path, hits = run(download_module, tmp_path, scenario)
    assert path.read_bytes() == b"x" * 2048
    assert hits == {"403": 1, "ok": 1}
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        ("resume", ["bytes=0-", "bytes=1000-"]),  # 服务器支持续传
        ("ignore", ["bytes=0-", "bytes=1000-"]),  # 不认 Range, 从头返回整个文件
        ("other", ["bytes=0-", "bytes=1000-", "bytes=0-"]),  # 镜像上的文件不一样
        ("503", ["bytes=0-", "bytes=1000-", "bytes=1000-"]),  # 临时故障不丢进度
    ],
)
def test_interrupted_download_resumes(
    download_module, tmp_path, monkeypatch, second, expected
):
    module, _, _ = download_module
    monkeypatch.setattr(module, "sleep", AsyncMock())  # 重试不必真的等
    payload = bytes(i % 251 for i in range(3000))
    ranges: list[str] = []

    async def handler(request: web.Request):
        ranges.append(request.headers["Range"])
        start = int(ranges[-1][6:-1])
        total = len(payload)
        if len(ranges) == 2:
            if second == "503":
                return web.Response(status=503)
            if second == "ignore":
                return web.Response(body=payload)
            if second == "other":
                total = 9999
        response = web.StreamResponse(
            status=206,
            headers={
                "Content-Range": f"bytes {start}-{total - 1}/{total}",
                "Content-Length": str(total - start),
            },
        )
        await response.prepare(request)
        await response.write(payload[start : 1000 if len(ranges) == 1 else None])
        if len(ranges) == 1 or total != len(payload):
            await asyncio.sleep(0.05)
            request.transport.close()
        return response

    async def main():
        app = web.Application()
        app.router.add_get("/v.mp4", handler)
        server = TestServer(app)
        await server.start_server()
        cfg = SimpleNamespace(
            max_size=1024 * 1024,
            download_timeout=10,
            download_retry_times=2,
            cache_dir=tmp_path,
        )
        downloader = module.Downloader(cfg)
        try:
            return await downloader.streamd(
                str(server.make_url("/v.mp4")),
                file_name="v.mp4",
                headers={"Range": "bytes=0-"},
            )
        finally:
            await downloader.close()
            await server.close()

    path = asyncio.run(main())
    assert path.read_bytes() == payload
    assert ranges == expected
    assert not list(tmp_path.glob("*.part"))


def test_merge_uses_backup_urls_for_video_and_audio(
    download_module, tmp_path, monkeypatch
):
    module, _, _ = download_module
    merged: list[tuple[str, str]] = []

    async def fake_merge(*, v_path, a_path, output_path):
        merged.append((v_path.name, a_path.name))
        output_path.write_bytes(b"merged")

    monkeypatch.setattr(module, "merge_av", fake_merge)

    async def scenario(downloader, base):
        return await downloader.download_av_and_merge(
            f"{base}/567",
            f"{base}/567",
            output_path=tmp_path / "out.mp4",
            v_backup_urls=[f"{base}/ok"],
            a_backup_urls=[f"{base}/ok"],
        )

    path, hits = run(download_module, tmp_path, scenario)
    assert path.read_bytes() == b"merged"
    assert len(merged) == 1
    assert hits["ok"] == 2


def test_cancelled_download_removes_partial_and_can_retry(download_module, tmp_path):
    async def scenario(downloader, base):
        task = downloader.download_img(f"{base}/stream", img_name="cancel.bin")
        async with asyncio.timeout(2):
            while not list(tmp_path.glob("*.part")):
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not list(tmp_path.glob("*.part"))
        assert not downloader._inflight
        path = await downloader.download_img(f"{base}/stream", img_name="cancel.bin")
        assert path.read_bytes() == b"x" * 2048

    _, hits = run(download_module, tmp_path, scenario)
    assert hits == {"stream": 2}


def test_all_urls_fail_reports_reason(download_module, tmp_path):
    _, exception, logs = download_module

    async def scenario(downloader, base):
        with pytest.raises(exception.DownloadException) as info:
            await downloader.download_img(
                f"{base}/500", img_name="b.bin", backup_urls=[f"{base}/404"]
            )
        return info.value.message

    message, hits = run(download_module, tmp_path, scenario)
    assert "HTTP 404" in message
    assert hits == {"500": 1, "404": 1}
    assert any(log.startswith("error: 下载失败: HTTP 404") for log in logs)
    assert not (tmp_path / "b.bin").exists()


def test_concurrent_same_file_downloads_once(download_module, tmp_path):
    async def scenario(downloader, base):
        first = downloader.download_img(f"{base}/slow", img_name="c.bin")
        await asyncio.sleep(0.1)
        second = downloader.download_img(f"{base}/slow", img_name="c.bin")
        return await asyncio.gather(first, second)

    (path1, path2), hits = run(download_module, tmp_path, scenario)
    assert path1 == path2
    assert hits == {"slow": 1}


def test_zero_size_and_size_limit(download_module, tmp_path):
    _, exception, _ = download_module

    async def scenario(downloader, base):
        with pytest.raises(exception.ZeroSizeException):
            await downloader.download_img(f"{base}/zero", img_name="d.bin")
        with pytest.raises(exception.SizeLimitException):
            await downloader.download_img(f"{base}/big", img_name="e.bin")

    run(download_module, tmp_path, scenario)
    assert not list(tmp_path.iterdir())


def test_html_page_is_not_saved_as_media(download_module, tmp_path):
    async def scenario(downloader, base):
        return await downloader.download_video(
            f"{base}/html", video_name="f.mp4", backup_urls=[f"{base}/ok"]
        )

    path, hits = run(download_module, tmp_path, scenario)
    assert hits == {"html": 1, "ok": 1}
    assert path.read_bytes() == b"x" * 2048


def test_full_range_header_passes_edgeone_567(download_module, tmp_path):
    _, exception, _ = download_module

    async def without_range(downloader, base):
        with pytest.raises(exception.DownloadException):
            await downloader.download_audio(f"{base}/edgeone", audio_name="a.m4a")

    async def with_range(downloader, base):
        return await downloader.download_audio(
            f"{base}/edgeone",
            audio_name="b.m4a",
            headers={"Range": "bytes=0-"},
        )

    run(download_module, tmp_path, without_range)
    path, hits = run(download_module, tmp_path, with_range)
    assert path.read_bytes() == b"x" * 2048
    assert hits == {"edgeone": 1}


def test_signed_url_keeps_original_encoding(download_module):
    module, _, _ = download_module
    signed = "https://p3.douyinpic.com/a.webp?x-signature=ab%2Fcd%3D"
    assert str(module._request_url(signed)) == signed
    assert module._request_url("https://a.com/图 1.jpg") == "https://a.com/图 1.jpg"
