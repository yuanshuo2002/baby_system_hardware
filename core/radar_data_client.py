# -*- coding: utf-8 -*-
"""
毫米波雷达数据客户端
用于从API获取毫米波雷达数据
"""

import requests
import threading
import time
from typing import List, Dict, Optional

class RadarDataClient:
    """毫米波雷达数据客户端"""
    
    def __init__(self, api_url: str = "http://223.247.96.246:30006/api/r60abd1/get_by_deviceid/R60ABD1", 
                 log_callback=None, 
                 data_callback=None):
        """
        初始化雷达数据客户端
        
        Args:
            api_url: 雷达数据API地址
            log_callback: 日志回调函数
            data_callback: 数据更新回调函数
        """
        self.api_url = api_url
        self.log_callback = log_callback
        self.data_callback = data_callback
        self._running = False
        self._thread = None
        self._last_data = None
        self._update_interval = 5  # 5秒更新一次
        self._current_interval = self._update_interval
        self._max_update_interval = 60
        self._consecutive_failures = 0
        self._last_error_log_time = 0
        self._error_log_interval = 30
    
    def log(self, message: str):
        """日志记录"""
        try:
            if self.log_callback:
                import threading
                if threading.current_thread().name == "MainThread":
                    self.log_callback(message)
                else:
                    print(f"[RadarDataClient] {message}")
            else:
                print(f"[RadarDataClient] {message}")
        except Exception as e:
            print(f"[RadarDataClient] 日志记录失败: {e}")
    
    def start(self):
        """启动数据获取线程"""
        if self._running:
            self.log("⚠️ 毫米波雷达数据获取已经在运行中")
            return
        
        self.log("🔄 准备启动毫米波雷达数据获取...")
        self._running = True
        self._thread = threading.Thread(target=self._fetch_data_loop, daemon=True, name="RadarDataThread")
        self._thread.start()
        self.log("✅ 毫米波雷达数据获取已启动")
        self.log(f"📡 API地址: {self.api_url}")
        self.log(f"🔄 更新间隔: {self._update_interval} 秒")
    
    def stop(self):
        """停止数据获取线程"""
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
        self.log("毫米波雷达数据获取已停止")
    
    def is_running(self) -> bool:
        """检查是否正在运行"""
        return self._running
    
    def get_last_data(self) -> Optional[Dict]:
        """获取最后一次的数据"""
        return self._last_data
    
    def _fetch_data_loop(self):
        """数据获取循环"""
        while self._running:
            try:
                data = self._fetch_data()
                if data:
                    self._last_data = data
                    if self.data_callback:
                        import threading
                        if threading.current_thread().name == "MainThread":
                            self.data_callback(data)
                        else:
                            # 在后台线程中，打印数据但不调用UI回调
                            print(f"[RadarDataClient] 获取到数据: {data}")
            except Exception as e:
                self.log(f"❌ 获取毫米波数据失败: {e}")
            
            # 等待下一次更新。接口异常时会指数退避，避免持续打坏上游服务。
            wait_seconds = int(max(1, self._current_interval))
            for _ in range(wait_seconds * 10):
                if not self._running:
                    break
                time.sleep(0.1)
    
    def _fetch_data(self) -> Optional[Dict]:
        """从API获取数据"""
        try:
            response = requests.get(self.api_url, timeout=10)
            if response.status_code >= 500:
                self._record_failure(f"HTTP {response.status_code}: 上游雷达服务暂不可用")
                return None
            response.raise_for_status()
            data = response.json()
            
            if data.get("success") and data.get("code") == 0:
                data_list = data.get("data_list", [])
                if data_list:
                    self._record_success()
                    # 返回最新的一条数据
                    latest_data = data_list[-1]
                    
                    # 检查时间戳是否为实时
                    timestamp = latest_data.get('timestamp')
                    if timestamp:
                        import datetime
                        import dateutil.parser
                        try:
                            data_time = dateutil.parser.parse(timestamp)
                            current_time = datetime.datetime.now(datetime.timezone.utc)
                            time_diff = current_time - data_time
                            
                            # 如果数据超过1小时，标记为历史数据
                            if time_diff.total_seconds() > 3600:
                                self._log_error_throttled(f"警告: 数据是历史数据，时间戳: {timestamp}")
                                latest_data['is_historical'] = True
                            else:
                                latest_data['is_historical'] = False
                        except Exception as e:
                            self._log_error_throttled(f"解析时间戳失败: {e}")
                            latest_data['is_historical'] = True
                    else:
                        latest_data['is_historical'] = True
                    
                    self.log(f"获取到毫米波数据: 心率={latest_data.get('heart_rate')}, 呼吸率={latest_data.get('breath_rate')}")
                    return latest_data
            else:
                self._record_failure(f"API返回错误: {data.get('message')}")
        except Exception as e:
            self._record_failure(f"请求API失败: {e}")
        
        return None

    def _record_success(self):
        self._consecutive_failures = 0
        self._current_interval = self._update_interval

    def _record_failure(self, message: str):
        self._consecutive_failures += 1
        multiplier = min(2 ** self._consecutive_failures, 12)
        self._current_interval = min(self._max_update_interval, self._update_interval * multiplier)
        self._log_error_throttled(f"{message}，{self._current_interval:.0f}s 后重试")

    def _log_error_throttled(self, message: str):
        now = time.time()
        if now - self._last_error_log_time >= self._error_log_interval:
            self._last_error_log_time = now
            self.log(message)
    
    def set_update_interval(self, interval: int):
        """设置更新间隔（秒）"""
        if interval > 0:
            self._update_interval = interval
            self._current_interval = interval
            self.log(f"更新间隔已设置为 {interval} 秒")
