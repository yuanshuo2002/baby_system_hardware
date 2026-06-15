import time
import threading
import os
import cv2

from config.settings import LANGGRAPH_INPUT_CHANNEL, SOOTHING_COMMANDS_CHANNEL
from services.vision import (
    CachedTextOverlayRenderer,
    FaceRecognitionSystem,
    PeriodicVideoUploadConfig,
    PeriodicVideoUploader,
    VideoRecognitionStatusLogConfig,
    VideoRecognitionStatusLogger,
    VideoRecognitionStatusUploadWorker,
    build_camera_action_event,
    build_long_crying_event,
    build_unknown_person_alert_command,
    is_critical_category,
    scene_signature_distance,
)


# ---------------------------------------------------------
# 视频 Agent 协调层
# ---------------------------------------------------------
class VideoAgent:
    def __init__(
        self,
        redis_client,
        log_callback,
        vision_config=None,
        baby_id_provider=None,
    ):
        self.redis_client = redis_client
        self.log_callback = log_callback
        vc = vision_config or {}
        self.preview_face_stride = max(1, int(vc.get("preview_face_detect_stride", 3)))
        self._preview_face_detection_enabled = bool(vc.get("preview_face_detection_enabled", True))
        processing_fps = float(vc.get("preview_processing_fps", vc.get("preview_fps", 10)) or 0)
        self._preview_process_interval = 1.0 / max(1.0, processing_fps) if processing_fps > 0 else 0.0
        self._last_preview_process_at = 0.0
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
        self.periodic_video_uploader = PeriodicVideoUploader(
            getattr(self.face_system, "remote_video_client", None),
            PeriodicVideoUploadConfig.from_mapping(vc),
            log_callback=self.log_msg,
        )
        self.video_status_upload_worker = VideoRecognitionStatusUploadWorker.from_mapping(
            vc,
            baby_id_provider=baby_id_provider,
            log_callback=self.log_msg,
        )
        self.video_status_upload_worker.start()
        self.video_status_logger = VideoRecognitionStatusLogger(
            VideoRecognitionStatusLogConfig.from_mapping(vc),
            upload_worker=self.video_status_upload_worker,
            baby_id_provider=baby_id_provider,
            log_callback=self.log_msg,
        )
        self._text_overlay = CachedTextOverlayRenderer(
            font_size=max(16, min(64, int(vc.get("preview_overlay_font_size", 40)))),
            max_lines=max(1, min(5, int(vc.get("preview_overlay_max_lines", 3)))),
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

    def set_status_context_provider(self, provider):
        if hasattr(self, "video_status_logger"):
            self.video_status_logger.set_sensor_data_provider(provider)

    def _handle_face_analysis_result(self, event_data):
        """摄像头动作识别结果直接进入 LangGraph，保留原来的后端保存/轮询链路。"""
        category = event_data.get("category", "")
        should_publish, same_state_retrigger = self._should_publish_state_category(category, event_data)
        try:
            self.video_status_logger.append(
                event_data,
                published_to_langgraph=should_publish,
                same_state_retrigger=same_state_retrigger,
            )
        except Exception as exc:
            self.log(f"视频识别状态日志写入失败: {exc}")
        if not should_publish:
            return False

        critical_state = is_critical_category(category)
        if critical_state:
            self.periodic_video_uploader.trigger(category, event_data)
        event = build_camera_action_event(
            category,
            event_data,
            critical_state=critical_state,
            same_state_retrigger=same_state_retrigger,
        )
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
        return scene_signature_distance(left, right)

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
        command = build_unknown_person_alert_command(alert_text)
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
            crying_event = build_long_crying_event(duration_seconds)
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
        if not self._preview_face_detection_enabled:
            return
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

    def _overlay_cached_response(self, frame):
        response = self.get_face_recognition_response()
        if response:
            return self._text_overlay.draw_text(frame, response, (10, 10))
        return frame

    def _should_process_preview_frame(self, now: float) -> bool:
        if self._preview_process_interval <= 0:
            return True
        if now - self._last_preview_process_at < self._preview_process_interval:
            return False
        self._last_preview_process_at = now
        return True

    def process_frame(self, frame):
        # 添加帧到视频录制器（使用原始帧，不包含检测框）
        self.periodic_video_uploader.add_frame(frame)
        self.face_system.video_recorder.add_frame(frame)

        self._preview_frame_seq += 1
        now = time.time()
        if not self._should_process_preview_frame(now):
            with self._detect_lock:
                faces = self._cached_faces if self._cached_faces is not None else []
            return self._overlay_cached_response(frame), faces

        if self._allow_action_without_face:
            self.face_system.trigger_recognition(frame)
        self._maybe_schedule_preview_detection(frame)
        with self._detect_lock:
            faces = self._cached_faces if self._cached_faces is not None else []

        return self._overlay_cached_response(frame), faces

    def start_thread(self):
        self.log("VideoAgent processing thread started.")

    def cleanup(self):
        """清理资源"""
        with self._detect_lock:
            self._closed = True
        if hasattr(self, 'video_status_logger'):
            self.video_status_logger.close()
        # 清理视频录制器
        if hasattr(self, 'periodic_video_uploader'):
            self.periodic_video_uploader.close()
        if hasattr(self.face_system, 'video_recorder'):
            self.face_system.video_recorder.discard()
            self.face_system.video_recorder.cleanup()
        self.log("VideoAgent 资源已清理")

