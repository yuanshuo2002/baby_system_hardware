import hashlib
import requests
import threading
import time
from typing import Optional, Callable, List, Dict, Any
from datetime import datetime

from core.vision_state_classifier import CATEGORY_KEYWORDS as STATE_CATEGORY_KEYWORDS
from core.vision_state_classifier import classify_baby_state


class VisionAPIClient:
    """视觉API客户端，用于轮询获取视觉分析结果并检测不同状态"""
    
    # 状态分类及关键词
    CATEGORY_KEYWORDS = STATE_CATEGORY_KEYWORDS
    
    def __init__(self, api_url: str = "http://223.247.96.246:30006/api/faceunderstand/list",
                 log_callback: Optional[Callable] = None,
                 ui_update_callback: Optional[Callable[[List[Dict[str, Any]]], None]] = None):
        self.api_url = api_url
        self.log_callback = log_callback
        self.ui_update_callback = ui_update_callback
        
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_check_time: Optional[str] = None
        self._processed_ids: set = set()
        self._bootstrap_pending = True

        self._danger_callback: Optional[Callable[[Dict[str, Any]], None]] = None
        self._check_interval = 5  # 默认每5秒检查一次
        self._current_interval = self._check_interval
        self._max_check_interval = 60
        self._consecutive_failures = 0
        self._last_error_log_time = 0
        self._error_log_interval = 30
        self._last_success_log_time = 0.0
        self._success_log_interval = 10.0
        self._latest_ui_signature = ""

        # 存储最新的视觉数据用于UI展示
        self._latest_vision_data: List[Dict[str, Any]] = []
        self._data_lock = threading.Lock()
        
    def log(self, message: str):
        """记录日志"""
        if self.log_callback:
            self.log_callback(f"[VisionAPI] {message}")
        else:
            print(f"[VisionAPI] {message}")

    def set_danger_callback(self, callback: Callable[[Dict[str, Any]], None]):
        """设置危险检测回调函数"""
        self._danger_callback = callback
        
    def set_check_interval(self, interval_seconds: float):
        """设置检查间隔（秒）"""
        self._check_interval = max(0.2, float(interval_seconds))
        self._current_interval = self._check_interval
        
    def _fetch_vision_data(self) -> Optional[List[Dict[str, Any]]]:
        """从视觉API获取数据"""
        try:
            response = requests.get(self.api_url, timeout=10)
            if response.status_code == 200:
                data = response.json()
                if data.get("success") and data.get("code") == 0:
                    self._record_success()
                    vision_list = data.get("data", {}).get("list", [])
                    self._log_success_throttled(f"获取到视觉数据 {len(vision_list)} 条")
                    return vision_list
                else:
                    self._record_failure(f"API返回错误: {data}")
            else:
                self._record_failure(f"HTTP错误: {response.status_code}")
        except requests.exceptions.Timeout:
            self._record_failure("请求超时")
        except requests.exceptions.RequestException as e:
            self._record_failure(f"请求异常: {e}")
        except Exception as e:
            self._record_failure(f"获取数据失败: {e}")
        return None

    def _record_success(self):
        self._consecutive_failures = 0
        self._current_interval = self._check_interval

    def _record_failure(self, message: str):
        self._consecutive_failures += 1
        multiplier = min(2 ** self._consecutive_failures, 12)
        self._current_interval = min(self._max_check_interval, self._check_interval * multiplier)
        self._log_error_throttled(f"{message}，{self._current_interval:.0f}s 后重试")

    def _log_error_throttled(self, message: str):
        now = time.time()
        if now - self._last_error_log_time >= self._error_log_interval:
            self._last_error_log_time = now
            self.log(message)

    def _log_success_throttled(self, message: str):
        now = time.time()
        if now - self._last_success_log_time >= self._success_log_interval:
            self._last_success_log_time = now
            self.log(message)

    def _stable_item_key(self, item: Dict[str, Any]) -> str:
        raw_id = item.get("id")
        if raw_id not in (None, ""):
            return f"id:{raw_id}"
        ts = str(item.get("timestamp") or "")
        url = str(item.get("imgurl") or "")
        content = str(item.get("imgcontent") or "")[:240]
        blob = f"{ts}|{url}|{content}".encode("utf-8", errors="ignore")
        return "h:" + hashlib.sha256(blob).hexdigest()[:40]
    
    def _classify_category(self, imgcontent: str) -> Optional[str]:
        """根据描述内容分类，返回对应的类别"""
        if not imgcontent:
            return None
        
        return classify_baby_state(imgcontent)
    
    def _process_vision_item(self, item: Dict[str, Any]):
        """处理单个视觉数据项"""
        key = self._stable_item_key(item)
        item_id = item.get("id")
        imgcontent = item.get("imgcontent", "")
        timestamp = item.get("timestamp", "")
        imgurl = item.get("imgurl", "")
        videofile = item.get("videofile", "")
        
        # 检查是否已经处理过
        if key in self._processed_ids:
            return
        
        self._processed_ids.add(key)
        if len(self._processed_ids) > 1000:
            # 保留最近的500个ID
            self._processed_ids = set(list(self._processed_ids)[-500:])
        
        # 分类检测
        category = self._classify_category(imgcontent)

        if category:
            info = {
                "id": item_id,
                "category": category,
                "description": imgcontent,
                "timestamp": timestamp,
                "image_url": imgurl,
                "video_url": videofile,
                "detected_at": time.time()
            }
            self.log(f"📋 检测到类别 [{category}]: {imgcontent}")
            
            if self._danger_callback:
                try:
                    self._danger_callback(info)
                except Exception as e:
                    self.log(f"回调执行失败: {e}")
    
    def _update_ui(self, vision_list: List[Dict[str, Any]]):
        """更新UI"""
        signature = self._vision_list_signature(vision_list)
        if signature == self._latest_ui_signature:
            return
        self._latest_ui_signature = signature

        with self._data_lock:
            self._latest_vision_data = vision_list[:20]  # 保留最新的20条
        
        if self.ui_update_callback:
            try:
                self.ui_update_callback(self._latest_vision_data)
            except Exception as e:
                self.log(f"UI更新失败: {e}")
    
    def get_latest_data(self) -> List[Dict[str, Any]]:
        """获取最新的视觉数据"""
        with self._data_lock:
            return self._latest_vision_data.copy()

    def _vision_list_signature(self, vision_list: List[Dict[str, Any]]) -> str:
        keys = [self._stable_item_key(item) for item in vision_list[:20]]
        return "|".join(keys)
    
    def _check_loop(self):
        """主检查循环"""
        self.log("视觉API监控线程已启动")
        
        while self._running:
            try:
                vision_list = self._fetch_vision_data()
                if vision_list is not None:
                    self._update_ui(vision_list)
                    if self._bootstrap_pending:
                        for item in vision_list:
                            self._processed_ids.add(self._stable_item_key(item))
                        self._bootstrap_pending = False
                        self.log(
                            "首包视觉列表已用于界面展示；历史条目已全部标记为已处理，"
                            "不会再次触发 LangGraph/模拟类状态链路"
                        )
                    else:
                        for item in reversed(vision_list):
                            self._process_vision_item(item)
            except Exception as e:
                self.log(f"检查循环异常: {e}")
            
            # 等待下一次检查。上游异常时指数退避，避免接口 5xx 时持续刷请求。
            wait_seconds = max(0.2, float(self._current_interval))
            elapsed = 0.0
            while self._running and elapsed < wait_seconds:
                step = min(0.1, wait_seconds - elapsed)
                time.sleep(step)
                elapsed += step
        
        self.log("视觉API监控线程已停止")
    
    def start(self):
        """启动视觉API监控"""
        if self._running:
            self.log("视觉API监控已在运行")
            return
        
        self._running = True
        self._bootstrap_pending = True
        self._thread = threading.Thread(target=self._check_loop, daemon=True, name="VisionAPIChecker")
        self._thread.start()
        self.log(f"视觉API监控已启动，检查间隔: {self._check_interval}秒")
    
    def stop(self):
        """停止视觉API监控"""
        if not self._running:
            return
        
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
        self.log("视觉API监控已停止")
    
    def is_running(self) -> bool:
        """检查是否正在运行"""
        return self._running
    
    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息"""
        return {
            "running": self._running,
            "processed_count": len(self._processed_ids),
            "check_interval": self._check_interval
        }
