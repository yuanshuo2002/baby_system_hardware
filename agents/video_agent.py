import time
import threading
import json
import os
import shutil
import tempfile
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import requests
from typing import Optional
from datetime import datetime
from collections import deque

from config.settings import LANGGRAPH_INPUT_CHANNEL, SOOTHING_COMMANDS_CHANNEL
from core.vision_state_classifier import classify_baby_state
from core.vision_api_client import VisionAPIClient


# ---------------------------------------------------------
# 视频录制类
# ---------------------------------------------------------
class VideoRecorder:
    def __init__(self, fps=10, record_duration=6, max_width=480):
        self.fps = max(1, int(fps))
        self.record_duration = max(1, int(record_duration))  # 录制时长（秒）
        self.max_width = max(160, int(max_width)) if max_width else 0
        self.buffer = deque()  # 用于存储视频帧的缓冲区
        self.max_frames = max(1, int(self.record_duration * self.fps))
        self.is_recording = False
        self.lock = threading.Lock()
        self.video_filename = None
        self.started_at = 0.0
        self._last_frame_saved_at = 0.0
    
    def start_recording(self):
        with self.lock:
            self.buffer = deque(maxlen=self.max_frames)
            self.is_recording = True
            self.started_at = time.time()
            self._last_frame_saved_at = 0.0
    
    def stop_recording(self):
        with self.lock:
            self.is_recording = False
            self.started_at = 0.0
            self._last_frame_saved_at = 0.0
    
    def add_frame(self, frame):
        now = time.time()
        with self.lock:
            if self.is_recording:
                min_interval = 1.0 / max(1, self.fps)
                if self._last_frame_saved_at and now - self._last_frame_saved_at < min_interval:
                    return
                self._last_frame_saved_at = now
                if self.max_width and frame.shape[1] > self.max_width:
                    scale = self.max_width / float(frame.shape[1])
                    frame = cv2.resize(
                        frame,
                        (self.max_width, max(1, int(frame.shape[0] * scale))),
                        interpolation=cv2.INTER_AREA,
                    )
                self.buffer.append(frame.copy())

    def discard(self):
        with self.lock:
            self.is_recording = False
            self.started_at = 0.0
            self._last_frame_saved_at = 0.0
            self.buffer.clear()
    
    def save_video(self):
        with self.lock:
            if not self.buffer:
                return None

            frames = list(self.buffer)

        first_frame = frames[0]
        height, width = first_frame.shape[:2]

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        video_filename = f"face_video_{timestamp}.mp4"

        # 避免 Windows 环境中 H.264/OpenH264 DLL 版本冲突。
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        out = cv2.VideoWriter(video_filename, fourcc, self.fps, (width, height))

        if not out.isOpened():
            fourcc = cv2.VideoWriter_fourcc(*'MJPG')
            video_filename = f"face_video_{timestamp}.avi"
            out = cv2.VideoWriter(video_filename, fourcc, self.fps, (width, height))
            if not out.isOpened():
                return None

        for frame in frames:
            if frame.shape[:2] != (height, width):
                frame = cv2.resize(frame, (width, height))
            out.write(frame)

        out.release()
        self.video_filename = video_filename
        return video_filename
    
    def cleanup(self):
        # 仅仅作为备用清理，主逻辑中会主动删除
        if self.video_filename and os.path.exists(self.video_filename):
            try:
                os.remove(self.video_filename)
            except:
                pass


class FaceRecognitionSystem:
    def __init__(self, log_callback=None, result_callback=None, alert_callback=None, vision_config=None):
        self.log_callback = log_callback
        self.result_callback = result_callback
        self.alert_callback = alert_callback
        vision_config = vision_config or {}
        self.api_response = ""
        self.response_lock = threading.Lock()
        self._api_state_lock = threading.Lock()
        self.api_busy = False
        self._last_recognition_time = 0
        self._recognition_interval = max(0.8, float(vision_config.get("recognition_interval_sec", 2.0)))
        self._consecutive_api_failures = 0
        self._api_backoff_until = 0.0
        self._max_api_backoff = max(5.0, float(vision_config.get("max_api_backoff_sec", 60.0)))
        self._last_api_error_log_time = 0.0
        self._api_error_log_interval = 20.0
        self._api_timeout_sec = max(3.0, float(vision_config.get("action_api_timeout_sec", 12.0)))
        self._api_jpeg_quality = max(35, min(95, int(vision_config.get("api_jpeg_quality", 72))))
        self._api_frame_max_width = max(0, int(vision_config.get("api_frame_max_width", 640)))

        self.api_url = os.getenv("BABY_VISION_ACTION_API_URL", vision_config.get("action_api_url", "http://223.247.96.246:30006/api/vlm/request_vl_url_multi"))
        self.storage_url = os.getenv("BABY_VISION_STORAGE_URL", vision_config.get("storage_url", "http://223.247.96.246:30006/api/faceunderstand/add"))
        self.upload_url = os.getenv("BABY_VISION_UPLOAD_URL", vision_config.get("upload_url", "http://223.247.96.246:30001/vlm_api/upload"))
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
        self._consecutive_api_failures = 0
        self._api_backoff_until = 0.0

    def _record_api_failure(self, message):
        self._consecutive_api_failures += 1
        backoff_seconds = min(self._max_api_backoff, self._recognition_interval * (2 ** self._consecutive_api_failures))
        self._api_backoff_until = time.time() + backoff_seconds
        self._log_api_error_throttled(f"{message}，暂停摄像头动作识别请求 {backoff_seconds:.0f}s 后重试")

    def _set_api_busy(self, busy: bool):
        with self._api_state_lock:
            self.api_busy = busy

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
        event = {
            "category": category,
            "description": response_text,
            "image_url": face_down_url,
            "scene_signature": scene_signature,
            "detected_at": time.time(),
        }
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
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
        """检查内容是否匹配任意状态关键词，只有匹配时才保存视频"""
        if not imgcontent:
            return False
        for keywords in VisionAPIClient.CATEGORY_KEYWORDS.values():
            for keyword in keywords:
                if keyword in imgcontent:
                    return True
        return False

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
                    self._record_api_success()
                    response_data = response.json()
                    response_text = str(response_data.get("message", ""))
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
        now = time.time()
        with self._api_state_lock:
            if self.api_busy:
                return False
            if now < self._api_backoff_until:
                return False
            if now - self._last_recognition_time < self._recognition_interval:
                return False
            self._last_recognition_time = now
            self.api_busy = True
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
            font = ImageFont.truetype("simhei.ttf", font_size)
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


class VideoAgent:
    def __init__(self, redis_client, log_callback, vision_config=None):
        self.redis_client = redis_client
        self.log_callback = log_callback
        vc = vision_config or {}
        self.preview_face_stride = max(1, int(vc.get("preview_face_detect_stride", 3)))
        detect_fps = float(vc.get("preview_face_detect_fps", 0) or 0)
        if detect_fps > 0:
            self._preview_detect_interval = 1.0 / max(1.0, detect_fps)
        else:
            preview_fps = max(1.0, float(vc.get("preview_fps", 15)))
            self._preview_detect_interval = self.preview_face_stride / preview_fps
        self._preview_frame_seq = 0
        self._cached_faces = None
        self._cached_detect_frame_shape = None
        self._last_preview_detect_at = 0.0
        self._allow_action_without_face = bool(vc.get("action_recognition_without_face", True))
        self._detect_busy = False
        self._detect_lock = threading.Lock()
        self._closed = False
        self._state_gate_lock = threading.Lock()
        self._active_category = ""
        self._active_category_since = 0.0
        self._pending_category = ""
        self._pending_category_count = 0
        self._pending_category_since = 0.0
        self._pending_category_last_at = 0.0
        self._state_transition_window = max(4.0, float(vc.get("state_transition_window_sec", 12.0)))
        self._state_transition_min_gap = max(0.5, float(vc.get("state_transition_min_gap_sec", 1.0)))
        self._default_state_confirmations = max(1, int(vc.get("state_transition_confirmations", 2)))
        self._sleep_to_happy_confirmations = max(1, int(vc.get("sleep_to_happy_confirmations", 4)))
        self._sleep_to_wake_confirmations = max(1, int(vc.get("sleep_to_wake_confirmations", 3)))
        self._active_scene_signature = ""
        self._same_state_scene_retrigger_enabled = bool(vc.get("same_state_scene_retrigger_enabled", True))
        self._same_state_scene_min_gap = max(1.0, float(vc.get("same_state_scene_min_gap_sec", 4.0)))
        self._same_state_scene_hamming_threshold = max(
            1,
            int(vc.get("same_state_scene_hamming_threshold", 18)),
        )
        self._state_confirmations = {
            "危险动作": max(1, int(vc.get("danger_action_confirmations", 1))),
            "哭闹": max(1, int(vc.get("crying_confirmations", 1))),
        }
        self.face_system = FaceRecognitionSystem(
            log_callback=self.log_msg,
            result_callback=self._handle_face_analysis_result,
            alert_callback=self._handle_unknown_person_alert,
            vision_config=vc,
        )
        self.face_cascade = None if self.face_system.net is not None else self._load_face_cascade()
        self.log("VideoAgent initialized with FaceRecognitionSystem.")
        self._last_crying_event_timestamp = 0
        self._deduplication_interval = 1.0

    def log(self, message):
        text = f"[VideoAgent] {message}"
        try:
            if self.log_callback:
                self.log_callback(text)
            else:
                print(text)
        except UnicodeEncodeError:
            safe_text = text.encode("gbk", errors="replace").decode("gbk")
            print(safe_text)

    def log_msg(self, message):
        self.log(message)

    def _handle_face_analysis_result(self, event_data):
        """摄像头动作识别结果直接进入 LangGraph，保留原来的后端保存/轮询链路。"""
        category = event_data.get("category", "")
        should_publish, same_state_retrigger = self._should_publish_state_category(category, event_data)
        if not should_publish:
            return False

        critical_state = category in ("危险动作", "哭闹")
        event = {
            "category": category,
            "description": event_data.get("description", ""),
            "timestamp": event_data.get("detected_at", time.time()),
            "source": "camera_action_api",
            "image_url": event_data.get("image_url", ""),
            "scene_signature": event_data.get("scene_signature", ""),
            "stable_confirmed": True,
            "force_dispatch": critical_state,
            "same_state_retrigger": same_state_retrigger,
        }
        self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, event)
        self.log(f"Published camera action event to LangGraph: {event}")
        return True

    def _required_confirmations_for_category(self, category: str) -> int:
        base = self._state_confirmations.get(category, self._default_state_confirmations)
        if self._active_category in ("熟睡", "侧睡趴睡"):
            if category == "高兴玩耍":
                return max(base, self._sleep_to_happy_confirmations)
            if category == "刚睡醒":
                return max(base, self._sleep_to_wake_confirmations)
        if self._active_category == "高兴玩耍" and category in ("熟睡", "侧睡趴睡"):
            return max(base, 2)
        return base

    def _scene_signature_distance(self, left: str, right: str) -> int | None:
        if not left or not right:
            return None
        try:
            return (int(left, 16) ^ int(right, 16)).bit_count()
        except Exception:
            return None

    def _same_state_scene_changed(self, scene_signature: str, now: float) -> bool:
        if not self._same_state_scene_retrigger_enabled or not scene_signature:
            return False
        if not self._active_scene_signature:
            self._active_scene_signature = scene_signature
            return False

        distance = self._scene_signature_distance(self._active_scene_signature, scene_signature)
        if distance is None:
            return False
        if distance < self._same_state_scene_hamming_threshold:
            self._active_scene_signature = scene_signature
            return False
        if now - self._active_category_since < self._same_state_scene_min_gap:
            self.log(
                f"同状态画面变化明显 distance={distance}，但间隔过短，等待下一次确认"
            )
            return False
        return True

    def _set_active_category(self, category: str, now: float, scene_signature: str = ""):
        self._active_category = category
        self._active_category_since = now
        self._active_scene_signature = scene_signature or self._active_scene_signature

    def _should_publish_state_category(self, category: str, event_data=None) -> tuple[bool, bool]:
        if not category:
            return False, False

        now = time.time()
        event_data = event_data or {}
        scene_signature = str(event_data.get("scene_signature", "") or "")
        with self._state_gate_lock:
            if category == self._active_category:
                self._pending_category = ""
                self._pending_category_count = 0
                if self._same_state_scene_changed(scene_signature, now):
                    self._set_active_category(category, now, scene_signature)
                    self.log(f"状态仍为 [{category}]，但画面主体/场景已变化，重新触发场景功能")
                    return True, True
                self.log(f"状态保持为 [{category}]，不重复触发")
                return False, False

            required = self._required_confirmations_for_category(category)
            if required <= 1:
                self._set_active_category(category, now, scene_signature)
                self._pending_category = ""
                self._pending_category_count = 0
                return True, False

            if category != self._pending_category or now - self._pending_category_since > self._state_transition_window:
                self._pending_category = category
                self._pending_category_count = 1
                self._pending_category_since = now
                self._pending_category_last_at = now
                self.log(f"候选新状态 [{category}] 1/{required}，等待稳定确认")
                return False, False

            if now - self._pending_category_last_at < self._state_transition_min_gap:
                self.log(f"候选新状态 [{category}] 间隔过短，等待下一帧确认")
                return False, False

            self._pending_category_count += 1
            self._pending_category_last_at = now
            if self._pending_category_count < required:
                self.log(f"候选新状态 [{category}] {self._pending_category_count}/{required}，等待稳定确认")
                return False, False

            self._set_active_category(category, now, scene_signature)
            self._pending_category = ""
            self._pending_category_count = 0
            return True, False

    def _handle_unknown_person_alert(self, alert_text: str, response_text: str):
        command = {
            "command": "play_text_to_speech",
            "state_id": "unknown_person_alert",
            "text": alert_text,
            "tts_params": {"priority": "alert"},
        }
        self.redis_client.publish(SOOTHING_COMMANDS_CHANNEL, command)
        self.log(f"Published unknown person voice alert: {response_text}")

    def _load_face_cascade(self):
        cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        cascade = cv2.CascadeClassifier(cascade_path)
        if cascade.empty():
            self.log(f"⚠️ Haar人脸检测模型加载失败: {cascade_path}")
            return None
        return cascade

    def handle_anomaly_event(self, event_data):
        current_timestamp = time.time()

        if (current_timestamp - self._last_crying_event_timestamp) < self._deduplication_interval:
            self.log(f"Ignoring duplicate anomaly event (deduplicated within {self._deduplication_interval}s).")
            return

        self._last_crying_event_timestamp = current_timestamp

        self.log(f"Received anomaly event: {event_data}")
        anomaly_type = event_data.get("anomaly_type")
        duration_seconds = event_data.get("duration_seconds", 0)

        if anomaly_type == "crying" and duration_seconds >= 60:
            crying_event = {
                "event": "baby_crying_long",
                "severity": "moderate",
                "timestamp": time.time(),
                "duration_seconds": duration_seconds
            }
            self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, crying_event)
            self.log(f"Published crying event to LangGraph: {crying_event}")
        else:
            self.log(f"Anomaly event ignored or not severe enough: {event_data}")

    def detect_faces_in_frame(self, frame):
        return self.face_system.detect_faces(frame)

    def trigger_face_recognition(self, frame):
        self.face_system.trigger_recognition(frame)

    def get_face_recognition_response(self):
        with self.face_system.response_lock:
            return self.face_system.api_response

    def _detect_faces_sync(self, frame):
        faces = self.face_system.detect_faces(frame)
        if faces is None:
            if self.face_cascade is None:
                faces = []
            else:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                faces = self.face_cascade.detectMultiScale(gray, 1.1, 4)
        return faces

    def _detect_faces_worker(self, frame):
        try:
            faces = self._detect_faces_sync(frame)
            with self._detect_lock:
                self._cached_faces = faces
                self._cached_detect_frame_shape = frame.shape[:2]
            if not self._allow_action_without_face and faces is not None and len(faces) > 0:
                self.face_system.trigger_recognition(frame)
        except Exception as e:
            self.log(f"预览人脸检测异常: {e}")
        finally:
            with self._detect_lock:
                self._detect_busy = False

    def _maybe_schedule_preview_detection(self, frame):
        now = time.time()
        with self._detect_lock:
            if self._closed or self._detect_busy:
                return
            if now - self._last_preview_detect_at < self._preview_detect_interval:
                return
            self._detect_busy = True
            self._last_preview_detect_at = now

        threading.Thread(
            target=self._detect_faces_worker,
            args=(frame.copy(),),
            daemon=True,
            name="PreviewFaceDetectThread",
        ).start()

    def process_frame(self, frame):
        # 添加帧到视频录制器（使用原始帧，不包含检测框）
        self.face_system.video_recorder.add_frame(frame)

        self._preview_frame_seq += 1
        if self._allow_action_without_face:
            self.face_system.trigger_recognition(frame)
        self._maybe_schedule_preview_detection(frame)
        with self._detect_lock:
            faces = self._cached_faces if self._cached_faces is not None else []

        response = self.get_face_recognition_response()
        if response:
            frame = self.face_system.draw_multiline_text_cv(frame, response, (10, 10), font_size=40)

        return frame, faces

    def start_thread(self):
        self.log("VideoAgent processing thread started.")

    def cleanup(self):
        """清理资源"""
        with self._detect_lock:
            self._closed = True
        # 清理视频录制器
        if hasattr(self.face_system, 'video_recorder'):
            self.face_system.video_recorder.discard()
            self.face_system.video_recorder.cleanup()
        self.log("VideoAgent 资源已清理")
