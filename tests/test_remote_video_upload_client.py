import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from pydantic import ValidationError

from adapters.video_api import (
    RemoteVideoApiClient,
    RemoteVideoClientConfig,
    RemoteVideoUploadRequest,
)


class RemoteVideoUploadRequestTest(unittest.TestCase):
    def test_rejects_missing_file(self):
        with self.assertRaises(ValidationError):
            RemoteVideoUploadRequest(
                device_sn="BB20240003",
                file_path=Path("/tmp/not-exist-baby-agent-video.mp4"),
            )

    def test_keeps_device_sn_and_file_path(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            tmp.write(b"fake video bytes")
            tmp.flush()

            body = RemoteVideoUploadRequest(
                device_sn="BB20240003",
                file_path=Path(tmp.name),
                video_content_text="  检测到哭闹\n需要关注  ",
            )

        self.assertEqual(body.device_sn, "BB20240003")
        self.assertEqual(body.file_path.name, Path(tmp.name).name)
        self.assertEqual(body.video_content_text, "检测到哭闹 需要关注")


class RemoteVideoApiClientTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received_device_sn = None
        self.received_filename = None
        self.received_content = None
        self.received_update_body = None
        self.received_update_video_id = None

        async def handle_upload(request):
            self.received_device_sn = request.query.get("device_sn")
            reader = await request.multipart()
            while True:
                field = await reader.next()
                if field is None:
                    break
                if field.name == "file":
                    self.received_filename = field.filename
                    self.received_content = await field.read()
            return web.json_response(
                {
                    "code": 0,
                    "message": "上传成功",
                    "success": True,
                    "data": {"id": 99, "video_url": "http://example.test/video.mp4"},
                }
            )

        async def handle_update(request):
            self.received_update_video_id = request.match_info["video_id"]
            self.received_update_body = await request.json()
            return web.json_response({"code": 0, "message": "更新成功", "success": True})

        self.app = web.Application()
        self.app.router.add_post("/api/v1/video/upload", handle_upload)
        self.app.router.add_put("/api/v1/video/update/{video_id}", handle_update)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/api/v1/video/upload"

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_posts_query_device_sn_multipart_file_and_content_text(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            tmp.write(b"fake video bytes")
            tmp.flush()
            client = RemoteVideoApiClient(
                RemoteVideoClientConfig(
                    enabled=True,
                    upload_url=self.url,
                    device_sn="BB20240003",
                    timeout_sec=2.0,
                )
            )

            result = await client.upload_file_path(
                tmp.name,
                video_content_text="检测到危险动作，请注意",
            )

        self.assertTrue(result.ok)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.video_id, 99)
        self.assertEqual(result.video_url, "http://example.test/video.mp4")
        self.assertTrue(result.content_text_updated)
        self.assertEqual(self.received_device_sn, "BB20240003")
        self.assertTrue(self.received_filename.endswith(".mp4"))
        self.assertEqual(self.received_content, b"fake video bytes")
        self.assertEqual(self.received_update_video_id, "99")
        self.assertEqual(
            self.received_update_body,
            {
                "video_url": "http://example.test/video.mp4",
                "video_content_text": "检测到危险动作，请注意",
            },
        )


if __name__ == "__main__":
    unittest.main()
