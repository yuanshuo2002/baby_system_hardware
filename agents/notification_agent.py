import requests
import time


class NotificationAgent:
    def __init__(self, redis_client, log_callback):
        self.redis_client = redis_client
        self.log_callback = log_callback
        self.wechat_api_url = "http://czshmily.cn:5000/push"
        self.wechat_openid = "oiF-v2HkflE7TM-YyltNRNT1XbFs"
        self._last_notification = None
        self._dedup_interval = 2.0
        self.log("NotificationAgent initialized.")

    def log(self, message):
        if self.log_callback:
            self.log_callback(f"[NotificationAgent] {message}")
        else:
            print(f"[NotificationAgent] {message}")

    def handle_notification_command(self, command_data):
        """处理通知指令"""
        import time
        import hashlib
        current_time = time.time()
        dedup_key = (command_data.get("type"), command_data.get("message"), command_data.get("anomaly_type"))
        
        self.log(f"[DEBUG] handle_notification_command 被调用，实例ID: {id(self)}")
        self.log(f"[DEBUG] command_data: {command_data}")

        if self._last_notification:
            last_type, last_msg, last_anomaly = self._last_notification
            if last_type == dedup_key[0] and last_msg == dedup_key[1] and last_anomaly == dedup_key[2]:
                if current_time - getattr(self, '_last_notification_time', 0) < self._dedup_interval:
                    self.log(f"[DEDUP] 忽略重复通知: {command_data}")
                    return

        self._last_notification = dedup_key
        self._last_notification_time = current_time

        self.log(f"Received notification command: {command_data}")

        notification_type = command_data.get("type")
        message = command_data.get("message", "宝宝异常提醒")
        anomaly_type = command_data.get("anomaly_type", "unknown")
        severity = command_data.get("severity", "info")

        if notification_type == "wechat":
            self._send_wechat_notification(message, anomaly_type, severity)
        elif notification_type == "sms":
            self._send_sms_notification(message)
        elif notification_type == "app":
            self._send_app_notification(message)
        elif notification_type == "all":
            self._send_wechat_notification(message, anomaly_type, severity)
            self._send_sms_notification(message)
            self._send_app_notification(message)
        else:
            self.log(f"Unknown notification type: {notification_type}")

    def _send_wechat_notification(self, message, anomaly_type="unknown", severity="info"):
        """发送微信公众号通知"""
        self.log(f"Sending WeChat notification: {message}")

        try:
            severity_map = {
                "danger": "alert",
                "moderate": "warning",
                "info": "info",
            }
            type_param = severity_map.get(severity, "info")

            params = {
                "msg": message,
                "openid": self.wechat_openid,
                "type": type_param
            }

            response = requests.get(self.wechat_api_url, params=params, timeout=5)

            if response.status_code == 200:
                try:
                    response_data = response.json()
                except ValueError:
                    response_data = {}

                result = response_data.get("result", {}) if isinstance(response_data, dict) else {}
                if isinstance(result, dict) and result.get("errcode") == 45015:
                    self.log("⚠️ 微信公众号推送未送达: 用户订阅超时或已取消订阅")
                    self.log(f"   推送内容: {message}")
                    return

                if isinstance(response_data, dict) and response_data.get("success") is False:
                    self.log(f"❌ 微信公众号推送失败: {response.text}")
                    return

                self.log("✅ 微信公众号推送成功")
                self.log(f"   消息类型: {type_param}")
                self.log(f"   推送内容: {message}")
            else:
                self.log(f"❌ 微信公众号推送失败: HTTP {response.status_code}")
                self.log(f"   响应内容: {response.text}")
        except requests.RequestException as e:
            self.log(f"❌ 微信公众号推送异常: {e}")

    def _send_sms_notification(self, message):
        """发送短信通知（占位符实现）"""
        self.log(f"Sending SMS notification: {message}")
        pass

    def _send_app_notification(self, message):
        """发送 App 通知（占位符实现）"""
        self.log(f"Sending App notification: {message}")
        pass