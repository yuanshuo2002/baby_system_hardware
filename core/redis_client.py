import redis
import threading
import json
import time
import concurrent.futures


class InMemoryRedisClient:
    """Redis 不可用时的最小兼容客户端。"""

    def ping(self):
        return True

    def close(self):
        pass


class RedisClient:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls, host='localhost', port=6379, db=0):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self, host='localhost', port=6379, db=0):
        if self._initialized:
            return
        self._use_in_memory = False
        self._callback_map = {}
        self._subscribed_channels = set()
        self._running = False
        self._thread = None
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="RedisCallback")
        try:
            self.client = redis.StrictRedis(host=host, port=port, db=db, decode_responses=True)
            self.client.ping()
            self.pubsub = self.client.pubsub()
            print(f"[RedisClient] Connected to Redis at {host}:{port}/{db}")
        except Exception as e:
            self.client = InMemoryRedisClient()
            self.pubsub = None
            self._use_in_memory = True
            print(f"[RedisClient] Redis 未连接，已切换到本地内存 Pub/Sub（仅当前进程内有效）: {e}")
        self._initialized = True

    def publish(self, channel: str, message: dict):
        """发布消息到指定频道"""
        try:
            if self._use_in_memory:
                callback = self._callback_map.get(channel)
                if callback:
                    threading.Thread(target=self._safe_callback, args=(channel, callback, message), daemon=True).start()
                print(f"[RedisClient:Memory] Published to {channel}: {message}")
                return
            self.client.publish(channel, json.dumps(message))
            print(f"[RedisClient] Published to {channel}: {message}")
        except Exception as e:
            print(f"[RedisClient] Error publishing to {channel}: {e}")

    def _safe_callback(self, channel, callback, message):
        try:
            callback(message)
        except Exception as e:
            print(f"[RedisClient:Memory] Callback error on {channel}: {e}")

    def subscribe(self, channel: str, callback):
        """订阅指定频道并设置回调函数"""
        if channel in self._callback_map:
            print(f"[RedisClient] Channel {channel} already subscribed with callback, skipping")
            return

        if channel in self._subscribed_channels:
            print(f"[RedisClient] Channel {channel} already subscribed at Redis level, skipping")
            self._callback_map[channel] = callback
            return

        if self._use_in_memory:
            self._subscribed_channels.add(channel)
            self._callback_map[channel] = callback
            print(f"[RedisClient:Memory] Subscribed to {channel} with callback ID: {id(callback)}")
            return

        self.pubsub.subscribe(channel)
        self._subscribed_channels.add(channel)
        print(f"[RedisClient] Subscribed to {channel} with callback ID: {id(callback)}")
        self._callback_map[channel] = callback

        if not self._running:
            self._running = True
            self._thread = threading.Thread(target=self._listen_for_messages, daemon=True)
            self._thread.start()

    def _listen_for_messages(self):
        """在单独的线程中监听消息"""
        for message in self.pubsub.listen():
            if message['type'] == 'message':
                try:
                    data = json.loads(message['data'])
                    channel = message['channel']
                    if hasattr(self, '_callback_map') and channel in self._callback_map:
                        self._executor.submit(self._callback_map[channel], data)
                    else:
                        print(f"[RedisClient] Received on {channel} (no specific callback): {data}")
                except json.JSONDecodeError:
                    print(f"[RedisClient] Received non-JSON message on {message['channel']}: {message['data']}")
                except Exception as e:
                    print(f"[RedisClient] Error processing message: {e}")
            elif message['type'] == 'subscribe':
                print(f"[RedisClient] Subscription confirmed for channel: {message['channel']}")
            if not self._running:
                break

    def _process_existing_messages(self, callback):
        """此方法不再用于处理消息，仅为兼容性保留或等待移除"""
        pass

    def is_using_in_memory(self) -> bool:
        """是否正在使用本地内存 Pub/Sub。"""
        return self._use_in_memory

    def unsubscribe(self, channel: str):
        """取消订阅频道"""
        if self._use_in_memory:
            self._subscribed_channels.discard(channel)
            self._callback_map.pop(channel, None)
            print(f"[RedisClient:Memory] Unsubscribed from {channel}")
            return
        self.pubsub.unsubscribe(channel)
        print(f"[RedisClient] Unsubscribed from {channel}")

    def stop(self):
        """停止监听线程和Pub/Sub客户端"""
        self._running = False
        if self._thread:
            self._thread.join(timeout=1)
        if self.pubsub:
            self.pubsub.close()
        if hasattr(self, "_executor"):
            self._executor.shutdown(wait=False, cancel_futures=True)
        self.client.close()
        print("[RedisClient] Stopped.")

    # 用于存储频道和回调映射，方便在 _listen_for_messages 中查找
    def set_callback_map(self, callback_map: dict):
        self._callback_map = callback_map
