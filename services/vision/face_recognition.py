from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from collections import deque

import cv2
import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

from .text_overlay import resolve_cjk_font_path

from adapters.video_api import RemoteVideoApiClient, RemoteVideoClientConfig
from contracts import VisionDetectionEvent
from core.vision_state_classifier import classify_baby_state
from services.vision.camera_capture import VideoRecorder
from .vision_state_adapter import is_critical_category
from .recognition_gate import RecognitionGateConfig, RecognitionRequestGate

class FaceRecognitionSystem:
    def __init__(self, log_callback=None, result_callback=None, alert_callback=None, vision_config=None):
        self.log_callback = log_callback
        self.result_callback = result_callback
        self.alert_callback = alert_callback
        vision_config = vision_config or {}
        self.api_response = ""
        self.response_lock = threading.Lock()
        self._last_recognition_time = 0
        self._recognition_interval = max(0.0, float(vision_config.get("recognition_interval_sec", 0.0)))
        self._request_gate = RecognitionRequestGate(
            RecognitionGateConfig(
                min_interval_sec=self._recognition_interval,
                error_backoff_initial_sec=max(0.0, float(vision_config.get("api_error_backoff_initial_sec", 0.0))),
                error_backoff_max_sec=max(0.0, float(vision_config.get("api_error_backoff_max_sec", 2.0))),
            )
        )
        self._last_api_error_log_time = 0.0
        self._api_error_log_interval = 20.0
        self._api_timeout_sec = max(3.0, float(vision_config.get("action_api_timeout_sec", 12.0)))
        self._api_jpeg_quality = max(35, min(95, int(vision_config.get("api_jpeg_quality", 72))))
        self._api_frame_max_width = max(0, int(vision_config.get("api_frame_max_width", 640)))

        self.api_url = os.getenv("BABY_VISION_ACTION_API_URL", vision_config.get("action_api_url", "http://223.247.96.246:30006/api/vlm/request_vl_url_multi"))
        self.storage_url = os.getenv("BABY_VISION_STORAGE_URL", vision_config.get("storage_url", "http://223.247.96.246:30006/api/faceunderstand/add"))
        self.upload_url = os.getenv("BABY_VISION_UPLOAD_URL", vision_config.get("upload_url", "http://223.247.96.246:30001/vlm_api/upload"))
        remote_video_config = RemoteVideoClientConfig.from_mapping(vision_config)
        self.remote_video_client = (
            RemoteVideoApiClient(remote_video_config, log_callback=self.log)
            if remote_video_config.enabled
            else None
        )
        self.confidence_threshold = max(0.3, min(0.95, float(vision_config.get("face_confidence_threshold", 0.6))))

        self.net = self._load_face_detector()
        self.video_recorder = VideoRecorder(
            fps=int(vision_config.get("record_fps", 10)),
            record_duration=int(vision_config.get("record_duration_sec", 6)),
            max_width=int(vision_config.get("record_frame_max_width", 480)),
        )

        self._unknown_alert_text = str(vision_config.get("unknown_person_alert_text", "检测到未知人员啦"))
        self._unknown_alert_cooldown = max(10.0, float(vision_config.get("unknown_person_alert_cooldown_sec", 90.0)))
        self._unknown_alert_min_confirmations = max(1, int(vision_config.get("unknown_person_alert_min_confirmations", 1)))
        self._unknown_alert_window = max(5.0, float(vision_config.get("unknown_person_alert_window_sec", 20.0)))
        self._unknown_alert_hits = deque()
        self._last_unknown_alert_time = 0.0

    def log(self, text):
        try:
            if self.log_callback:
                self.log_callback(text)
            else:
                print(text)
        except UnicodeEncodeError:
            safe_text = text.encode("gbk", errors="replace").decode("gbk")
            print(safe_text)

    def _log_api_error_throttled(self, text):
        now = time.time()
        if now - self._last_api_error_log_time >= self._api_error_log_interval:
            self._last_api_error_log_time = now
            self.log(text)

    def _record_api_success(self):
        self._request_gate.record_success()

    def _record_api_failure(self, message):
        backoff_seconds = self._request_gate.record_failure()
        if backoff_seconds > 0:
            self._log_api_error_throttled(f"{message}，动作识别请求退避 {backoff_seconds:.1f}s 后重试")
        else:
            self._log_api_error_throttled(f"{message}，继续实时尝试下一帧")

    def _set_api_busy(self, busy: bool):
        if not busy:
            self._request_gate.release()

    @property
    def api_busy(self) -> bool:
        return self._request_gate.busy

    def _classify_response_category(self, text):
        return classify_baby_state(text)

    def _frame_scene_signature(self, frame):
        """Return a tiny perceptual hash for same-state scene change detection."""
        try:
            small = cv2.resize(frame, (9, 8), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            diff = gray[:, 1:] > gray[:, :-1]
            value = 0
            for bit in diff.flatten():
                value = (value << 1) | int(bool(bit))
            return f"{value:016x}"
        except Exception:
            return ""

    def _emit_analysis_result(self, response_text, face_down_url="", scene_signature=""):
        category = self._classify_response_category(response_text)
        if not category or not self.result_callback:
            return False
        event = VisionDetectionEvent(
            category=category,
            description=response_text,
            image_url=face_down_url,
            scene_signature=scene_signature,
            detected_at=time.time(),
        ).to_dict()
        try:
            return bool(self.result_callback(event))
        except Exception as e:
            self.log(f"摄像头识别结果回调失败: {e}")
            return False

    def _is_unknown_person_positive(self, text: str) -> bool:
        if not text:
            return False
        compact = str(text).replace(" ", "").replace("\n", "")
        negative_phrases = (
            "未检测到未知人员",
            "没有检测到未知人员",
            "未发现未知人员",
            "没有发现未知人员",
            "无未知人员",
            "没有未知人员",
            "未检测到陌生人",
            "没有检测到陌生人",
            "未发现陌生人",
            "没有发现陌生人",
            "无陌生人",
            "没有陌生人",
            "不是未知人员",
        )
        if any(phrase in compact for phrase in negative_phrases):
            return False
        positive_phrases = ("未知人员", "陌生人", "陌生人员", "陌生面孔", "陌生成人", "陌生访客")
        return any(phrase in compact for phrase in positive_phrases)

    def _maybe_emit_unknown_person_alert(self, response_text: str):
        if not self._is_unknown_person_positive(response_text):
            return
        now = time.time()

        while self._unknown_alert_hits and now - self._unknown_alert_hits[0] > self._unknown_alert_window:
            self._unknown_alert_hits.popleft()
        self._unknown_alert_hits.append(now)

        if len(self._unknown_alert_hits) < self._unknown_alert_min_confirmations:
            self.log(
                f"检测到未知人员候选，等待确认 "
                f"({len(self._unknown_alert_hits)}/{self._unknown_alert_min_confirmations})"
            )
            return

        if now - self._last_unknown_alert_time < self._unknown_alert_cooldown:
            remaining = int(self._unknown_alert_cooldown - (now - self._last_unknown_alert_time))
            self.log(f"未知人员提醒已触发过，{remaining}s 内不重复播报")
            return

        self._last_unknown_alert_time = now
        if not self.alert_callback:
            self.log(f"⚠️ {self._unknown_alert_text}")
            return

        try:
            self.alert_callback(self._unknown_alert_text, response_text)
            self.log(f"⚠️ 已播报未知人员提醒: {self._unknown_alert_text}")
        except Exception as e:
            self.log(f"未知人员语音提醒失败: {e}")

    def _load_face_detector(self):
        # 尝试多个路径查找模型文件
        project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        possible_paths = [
            os.path.join(project_root, "deploy.prototxt"),
            os.path.join(project_root, "face_rec", "deploy.prototxt"),
            "deploy.prototxt"
        ]
        
        prototxt_path = None
        model_path = None
        
        for path in possible_paths:
            if os.path.exists(path):
                prototxt_path = os.path.abspath(path)
                model_path = path.replace("deploy.prototxt", "res10_300x300_ssd_iter_140000.caffemodel")
                if os.path.exists(model_path):
                    model_path = os.path.abspath(model_path)
                    break
        
        if not (prototxt_path and model_path and os.path.exists(prototxt_path) and os.path.exists(model_path)):
            self.log("⚠️ 未找到DNN模型文件，视觉将退化为Haar检测（仍可用）")
            return None
        temp_dir = None
        try:
            load_prototxt_path = prototxt_path
            load_model_path = model_path

            # OpenCV DNN 在 Windows 下对中文路径支持不稳定，复制到临时英文路径再加载。
            try:
                (prototxt_path + model_path).encode("ascii")
            except UnicodeEncodeError:
                temp_dir = tempfile.mkdtemp(prefix="baby_agent_dnn_")
                load_prototxt_path = os.path.join(temp_dir, "deploy.prototxt")
                load_model_path = os.path.join(temp_dir, "res10_300x300_ssd_iter_140000.caffemodel")
                shutil.copy2(prototxt_path, load_prototxt_path)
                shutil.copy2(model_path, load_model_path)

            net = cv2.dnn.readNetFromCaffe(load_prototxt_path, load_model_path)
            net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
            net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
            self.log("✅ DNN人脸检测模型加载成功")
            return net
        except Exception as e:
            self.log(f"❌ DNN模型加载失败: {e}，将退化为Haar检测")
            return None
        finally:
            if temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)

    def detect_faces(self, frame):
        if self.net is None:
            return None

        (h, w) = frame.shape[:2]
        blob = cv2.dnn.blobFromImage(cv2.resize(frame, (300, 300)), 1.0, (300, 300), (104.0, 177.0, 123.0))
        self.net.setInput(blob)
        detections = self.net.forward()
        faces = []
        for i in range(0, detections.shape[2]):
            confidence = float(detections[0, 0, i, 2])
            if confidence > self.confidence_threshold:
                box = detections[0, 0, i, 3:7] * np.array([w, h, w, h])
                (startX, startY, endX, endY) = box.astype("int")
                startX, startY = max(0, startX), max(0, startY)
                endX, endY = min(w - 1, endX), min(h - 1, endY)
                faces.append((startX, startY, endX - startX, endY - startY))
        return faces

    def upload_video_file(self, file_path):
        """
        上传视频文件到指定的接口，并返回服务器返回的视频URL
        """
        if self.remote_video_client:
            result = self.remote_video_client.upload_file_path_sync(file_path)
            if result.ok:
                return result.video_url
            return None
        return self._upload_video_file_legacy(file_path)

    def _upload_video_file_legacy(self, file_path):
        """旧文件服务上传入口。新 video/upload 未启用时才使用。"""
        if not os.path.exists(file_path):
            self.log(f"上传失败：文件不存在 {file_path}")
            return None

        try:
            # 打开文件
            with open(file_path, 'rb') as f:
                # 构造 multipart/form-data 数据
                files = {'file': f}
                data = {'userid': '66'}
                
                self.log(f"正在上传视频: {file_path} ...")
                
                # 注意：虽然你的 curl 写的是 GET，但标准文件上传通常是 POST。
                # 这里优先尝试 POST。如果服务器强制 GET 且报错，请将下方 requests.post 改为 requests.get (虽然不推荐)
                response = requests.post(self.upload_url, files=files, data=data, timeout=60)
                
                if response.status_code == 200:
                    resp_json = response.json()
                    # 提取 message 字段中的 URL
                    video_url = resp_json.get('message', '')
                    self.log(f"视频上传成功，URL: {video_url}")
                    return video_url
                else:
                    self.log(f"视频上传失败: Code {response.status_code}, Msg: {response.text}")
                    return None
        except Exception as e:
            self.log(f"上传过程发生异常: {e}")
            return None

    def _save_face_to_storage(self, face_down_url, imgcontent, video_url=None):
        try:
            headers = {"Content-Type": "application/json"}
            data = {"imgurl": face_down_url, "imgcontent": imgcontent}
            
            # 如果有视频URL，则添加
            if video_url:
                data["video_url"] = video_url
                data["videofile"] = video_url
            
            response = requests.post(self.storage_url, headers=headers, json=data, timeout=30)
            
            if response.status_code == 200:
                self.log(f"业务数据保存成功")
            else:
                self.log(f"业务数据保存失败: HTTP {response.status_code}")
        except Exception as e:
            self.log(f"业务数据保存异常: {str(e)}")

    def _process_video_upload(self, face_down_url, imgcontent):
        """在后台线程处理视频保存和上传"""
        try:
            # 延长录制时间
            self.log("检测到结果，延长录制 2 秒...")
            time.sleep(2)  
            
            # 保存本地视频
            local_video_path = self.video_recorder.save_video()
            self.video_recorder.discard()
            
            remote_video_url = None
            if local_video_path:
                # 上传视频到文件服务器
                remote_video_url = self.upload_video_file(local_video_path)
                
                # 上传成功后，删除本地文件
                try:
                    os.remove(local_video_path)
                    self.log(f"已删除本地临时文件: {local_video_path}")
                except Exception as del_e:
                    self.log(f"删除本地文件失败: {del_e}")
            
            # 将所有信息保存到业务后台
            self._save_face_to_storage(face_down_url, imgcontent, remote_video_url)
        except Exception as e:
            self.log(f"视频处理出错: {e}")
            # 即使出错也尝试保存图片信息
            try:
                self._save_face_to_storage(face_down_url, imgcontent, None)
            except:
                pass
    
    def _should_save_video(self, imgcontent: str) -> bool:
        """Legacy video storage fallback, restricted to critical states only."""
        if not imgcontent:
            return False
        category = classify_baby_state(imgcontent)
        if not category or not is_critical_category(category):
            return False
        return self.remote_video_client is None

    def _post_frame_for_analysis(self, img_bytes):
        """调用动作识别接口。兼容常见 multipart 字段名，避免后端字段调整后直接失效。"""
        file_payload = ("face.jpg", img_bytes, "image/jpeg")
        response = requests.post(
            self.api_url,
            files={"image": file_payload},
            timeout=self._api_timeout_sec
        )
        if response.status_code in (400, 415, 422):
            response = requests.post(
                self.api_url,
                files={"file": file_payload},
                timeout=self._api_timeout_sec
            )
        return response

    @staticmethod
    def _is_action_api_failure_message(text: str) -> bool:
        if not text:
            return False
        normalized = str(text).strip()
        return normalized.startswith("发送失败") or (
            "状态码:" in normalized and "错误信息" in normalized
        )

    @staticmethod
    def _action_api_failure_summary(text: str) -> str:
        text = " ".join(str(text or "").split())
        if not text:
            return "空响应"
        return text[:160]

    def _api_thread_task(self, frame):
        if self._api_frame_max_width and frame.shape[1] > self._api_frame_max_width:
            scale = self._api_frame_max_width / float(frame.shape[1])
            frame = cv2.resize(
                frame,
                (self._api_frame_max_width, max(1, int(frame.shape[0] * scale))),
                interpolation=cv2.INTER_AREA,
            )
        scene_signature = self._frame_scene_signature(frame)
        encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), self._api_jpeg_quality]
        ok, img_encoded = cv2.imencode(".jpg", frame, encode_param)
        if not ok:
            with self.response_lock:
                self.api_response = "API请求失败: 摄像头画面编码失败"
            self.video_recorder.discard()
            self._set_api_busy(False)
            return

        face_down_url = ""
        should_save_video = False
        response_text = ""

        try:
            response = self._post_frame_for_analysis(img_encoded.tobytes())

            if response.status_code == 200:
                try:
                    response_data = response.json()
                    response_text = str(response_data.get("message", ""))
                    if self._is_action_api_failure_message(response_text):
                        self._record_api_failure(
                            "摄像头动作识别API业务失败: "
                            f"{self._action_api_failure_summary(response_text)}"
                        )
                        response_text = ""
                        with self.response_lock:
                            self.api_response = "动作识别服务暂不可用"
                        return

                    self._record_api_success()
                    face_down_url = response_data.get("face_down_url", "")
                    should_save_video = self._should_save_video(response_text)
                    self.log(f"API响应: {response_text}")

                    with self.response_lock:
                        self.api_response = response_text
                except Exception as e:
                    self.log(f"逻辑处理出错: {e}")
                    with self.response_lock:
                        self.api_response = response.text
            else:
                self._record_api_failure(f"摄像头动作识别API错误: HTTP {response.status_code}")
                with self.response_lock:
                    self.api_response = f"API错误: {response.status_code}"
        except Exception as e:
            self._record_api_failure(f"摄像头动作识别API请求失败: {e}")
            with self.response_lock:
                self.api_response = f"API请求失败: {e}"
        finally:
            self._set_api_busy(False)

        event_accepted = self._emit_analysis_result(response_text, face_down_url, scene_signature)
        if not event_accepted and not self._is_unknown_person_positive(response_text):
            face_down_url = ""
            should_save_video = False

        # 语音提醒、视频上传和业务保存都是耗时操作，不能放在 response_lock 里，
        # 否则摄像头线程每帧读取识别文本时会被网络请求或音频加载卡住。
        self._maybe_emit_unknown_person_alert(response_text)

        if face_down_url:
            if should_save_video:
                threading.Thread(
                    target=self._process_video_upload,
                    args=(face_down_url, response_text),
                    daemon=True,
                    name="FaceVideoUploadThread",
                ).start()
            else:
                self.video_recorder.discard()
                threading.Thread(
                    target=self._save_face_to_storage,
                    args=(face_down_url, response_text, None),
                    daemon=True,
                    name="FaceStorageThread",
                ).start()
        else:
            self.video_recorder.discard()

    def trigger_recognition(self, frame):
        if not self._request_gate.try_acquire():
            return False
        self._last_recognition_time = time.time()
        # 开始录制视频
        self.video_recorder.start_recording()
        threading.Thread(
            target=self._api_thread_task,
            args=(frame.copy(),),
            daemon=True,
            name="FaceActionApiThread",
        ).start()
        return True

    def draw_multiline_text_cv(self, img, text, position, font_size=30, color=(0, 255, 255)):
        if not text:
            return img
        img_pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(img_pil)
        try:
            font = ImageFont.truetype(resolve_cjk_font_path(), font_size)
        except Exception:
            font = ImageFont.load_default()

        x, y = position
        max_width = img.shape[1] - x - 10
        lines = []
        paragraphs = str(text).splitlines()

        for paragraph in paragraphs:
            current_line = ""
            for ch in paragraph:
                test_line = current_line + ch
                bbox = draw.textbbox((0, 0), test_line, font=font)
                w = bbox[2] - bbox[0]
                if w <= max_width:
                    current_line = test_line
                else:
                    if current_line:
                        lines.append(current_line)
                    current_line = ch
            if current_line:
                lines.append(current_line)

        for i, line in enumerate(lines[:3]):
            y_pos = y + i * (font_size + 6)
            draw.text((x, y_pos), line, font=font, fill=color)

        return cv2.cvtColor(np.array(img_pil), cv2.COLOR_RGB2BGR)



