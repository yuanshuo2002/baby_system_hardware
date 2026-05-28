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

            body = RemoteVideoUploadRequest(device_sn="BB20240003", file_path=Path(tmp.name))

        self.assertEqual(body.device_sn, "BB20240003")
        self.assertEqual(body.file_path.name, Path(tmp.name).name)


class RemoteVideoApiClientTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received_device_sn = None
        self.received_filename = None
        self.received_content = None

        async def handle_upload(request):
            self.received_device_sn = request.query.get("device_sn")
            reader = await request.multipart()
            field = await reader.next()
            self.received_filename = field.filename
            self.received_content = await field.read()
            return web.json_response(
                {
                    "code": 0,
                    "message": "上传成功",
                    "success": True,
                    "data": {"video_url": "http://example.test/video.mp4"},
                }
            )

        self.app = web.Application()
        self.app.router.add_post("/api/v1/video/upload", handle_upload)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/api/v1/video/upload"

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_posts_query_device_sn_and_multipart_file(self):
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

            result = await client.upload_file_path(tmp.name)

        self.assertTrue(result.ok)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.video_url, "http://example.test/video.mp4")
        self.assertEqual(self.received_device_sn, "BB20240003")
        self.assertTrue(self.received_filename.endswith(".mp4"))
        self.assertEqual(self.received_content, b"fake video bytes")


if __name__ == "__main__":
    unittest.main()
