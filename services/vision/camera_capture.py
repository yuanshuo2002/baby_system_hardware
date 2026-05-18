from __future__ import annotations

import os
import threading
import time
from collections import deque
from datetime import datetime

import cv2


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



