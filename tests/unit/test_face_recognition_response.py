import unittest

from services.vision.face_recognition import FaceRecognitionSystem


class FaceRecognitionApiResponseTest(unittest.TestCase):
    def test_detects_business_failure_message_inside_http_200(self):
        text = '发送失败，状态码: 404,错误信息:{"detail":"Not Found"}'

        self.assertTrue(FaceRecognitionSystem._is_action_api_failure_message(text))

    def test_keeps_normal_recognition_text(self):
        text = "[哭闹]宝宝正在哭闹，可能需要安抚。"

        self.assertFalse(FaceRecognitionSystem._is_action_api_failure_message(text))


if __name__ == "__main__":
    unittest.main()
