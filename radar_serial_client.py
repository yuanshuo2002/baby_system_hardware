# -*- coding: utf-8 -*-
"""
R60ABD1 毫米波雷达串口通信模块
基于海凌科 R60ABD1 60GHz 毫米波雷达 UART 协议解析

树莓派硬件连接参考:
- 雷达 TX -> 树莓派 RX (GPIO15 / UART_RXD0 / /dev/ttyAMA0 或 /dev/serial0)
- 雷达 RX -> 树莓派 TX (GPIO14 / UART_TXD0)
- 雷达 5V/GND -> 树莓派 5V/GND
- 波特率: 115200

注意: 树莓派需先启用串口
    sudo raspi-config -> Interfacing Options -> Serial -> No -> Yes
    或使用: sudo systemctl disable bluetooth (释放 /dev/ttyAMA0)
"""

import argparse
import glob
import os
import serial
import threading
import time
# import struct  # unused
from typing import Optional, Dict, Callable
from dataclasses import dataclass, field
from collections import deque


DEFAULT_SERIAL_PORTS = [
    "/dev/serial0",
    "/dev/ttyAMA0",
    "/dev/ttyS0",
    "/dev/ttyS1",
    "/dev/ttyS2",
    "/dev/ttyS3",
    "/dev/ttyS4",
    "/dev/ttyS5",
    "/dev/ttyS6",
    "/dev/ttyS7",
    "/dev/ttyS8",
    "/dev/ttyUSB0",
    "/dev/ttyACM0",
]


def discover_serial_ports(user_ports: Optional[list[str]] = None) -> list[str]:
    """Return existing serial device candidates without assuming Raspberry Pi paths only."""
    candidates: list[str] = []
    for port in user_ports or []:
        if port:
            candidates.append(port)
    candidates.extend(DEFAULT_SERIAL_PORTS)
    for pattern in ("/dev/serial/by-id/*", "/dev/serial/by-path/*", "/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyAMA*", "/dev/ttyS*"):
        candidates.extend(glob.glob(pattern))

    seen: set[str] = set()
    result: list[str] = []
    for port in candidates:
        if port in seen:
            continue
        seen.add(port)
        if os.path.exists(port):
            result.append(port)
    return result


def _radar_log_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "radar_detection.log")


@dataclass
class RadarSensorData:
    """雷达传感器数据封装"""
    timestamp: float = 0.0

    # 人体存在检测 (0x80)
    presence_status: int = 0          # 0=无人, 1=有人
    motion_status: int = 0            # 0=无运动, 1=静止, 2=活跃运动
    movement_parameter: int = 0       # 体动参数 (0-100)
    human_distance: int = 0           # 人体距离 (cm)
    human_position_x: int = 0         # 人体方位 X
    human_position_y: int = 0         # 人体方位 Y
    human_position_z: int = 0         # 人体方位 Z

    # 呼吸监测 (0x81)
    breath_status: int = 0            # 1=正常, 2=过快, 3=过慢, 4=无呼吸
    breath_value: int = 0             # 呼吸率 (次/分)
    breath_waveform: list = field(default_factory=list)

    # 心率监测 (0x85)
    heart_rate_value: int = 0         # 心率 (bpm)
    heart_rate_waveform: list = field(default_factory=list)

    # 睡眠监测 (0x84)
    bed_status: int = 0               # 0=离床, 1=入床
    sleep_status: int = 0             # 0=深睡, 1=浅睡, 2=清醒, 3=无
    awake_duration: int = 0           # 清醒时长 (分钟)
    light_sleep_duration: int = 0     # 浅睡时长 (分钟)
    deep_sleep_duration: int = 0      # 深睡时长 (分钟)
    sleep_quality_score: int = 0      # 睡眠质量评分 (0-100)

    # 睡眠综合状态 (0x84 0x0C)
    sleep_comprehensive: dict = field(default_factory=dict)

    # 雷达状态
    system_initialized: bool = False
    radar_in_range: bool = True

    def to_dict(self) -> Dict:
        """转换为字典格式 (兼容原有 API 数据结构)"""
        return {
            "timestamp": self.timestamp,
            "heart_rate": self.heart_rate_value,
            "breath_rate": self.breath_value,
            "distance": self.human_distance,
            "movement": self.movement_parameter,
            "presence": self.presence_status,
            "motion_status": self.motion_status,
            "breath_status": self.breath_status,
            "bed_status": self.bed_status,
            "sleep_status": self.sleep_status,
            "sleep_quality_score": self.sleep_quality_score,
            "position": {
                "x": self.human_position_x,
                "y": self.human_position_y,
                "z": self.human_position_z
            },
            "system_initialized": self.system_initialized,
            "radar_in_range": self.radar_in_range,
            "source": "serial"
        }

    def is_valid_vital_signs(self) -> bool:
        """判断生命体征数据是否有效"""
        return (self.heart_rate_value > 0 and self.breath_value > 0 and
                self.presence_status == 1)

    def is_valid_presence(self) -> bool:
        """判断雷达是否检测到有效人体存在（用于过滤无人环境的误报）"""
        return self.presence_status == 1 and self.system_initialized and self.radar_in_range

    def to_vital_signs(self) -> "RadarVitalSigns":
        """转换为统一模型 RadarVitalSigns"""
        from core.models import RadarVitalSigns
        return RadarVitalSigns(
            timestamp=self.timestamp,
            heart_rate=self.heart_rate_value,
            breath_rate=self.breath_value,
            distance=self.human_distance,
            movement=self.movement_parameter,
            presence=self.presence_status,
            motion_status=self.motion_status,
            breath_status=self.breath_status,
            bed_status=self.bed_status,
            sleep_status=self.sleep_status,
            sleep_quality_score=self.sleep_quality_score,
            position={
                "x": self.human_position_x,
                "y": self.human_position_y,
                "z": self.human_position_z,
            },
            system_initialized=self.system_initialized,
            radar_in_range=self.radar_in_range,
            source="serial",
        )

    def get_anomaly_flags(self) -> Dict[str, bool]:
        """获取异常标记字典"""
        return {
            "no_presence": self.presence_status == 0,
            "no_breath": self.breath_status == 4,
            "abnormal_breath": self.breath_status in [2, 3],
            "abnormal_heart_rate": self.heart_rate_value > 0 and (self.heart_rate_value < 60 or self.heart_rate_value > 160),
            "dangerous_distance": self.human_distance > 200,  # 距离过远可能表示跌落
            "high_activity": self.motion_status == 2 and self.movement_parameter > 80,
            "leave_bed": self.bed_status == 0,
        }


class R60ABD1SerialClient:
    """
    R60ABD1 毫米波雷达串口客户端
    负责通过 UART 直接读取雷达原始数据并解析
    """

    # 协议常量
    FRAME_HEADER = bytes([0x53, 0x59])
    FRAME_TAIL = bytes([0x54, 0x43])

    # 控制字
    CTRL_HEARTBEAT = 0x01
    CTRL_SYSTEM = 0x05
    CTRL_RADAR_RANGE = 0x07
    CTRL_PRESENCE = 0x80
    CTRL_BREATH = 0x81
    CTRL_SLEEP = 0x84
    CTRL_HEART_RATE = 0x85

    def __init__(self,
                 port: str = "/dev/ttyAMA0",
                 baudrate: int = 115200,
                 log_callback: Optional[Callable] = None,
                 data_callback: Optional[Callable[[RadarSensorData], None]] = None):
        """
        初始化雷达串口客户端

        Args:
            port: 串口设备路径，树莓派通常为 /dev/ttyAMA0 或 /dev/serial0
            baudrate: 波特率，R60ABD1 默认为 115200
            log_callback: 日志回调函数
            data_callback: 数据更新回调函数
        """
        self.port = port
        self.baudrate = baudrate
        self.log_callback = log_callback
        self.data_callback = data_callback

        self._serial: Optional[serial.Serial] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._read_buffer = bytearray()

        self._latest_data = RadarSensorData()
        self._data_lock = threading.Lock()
        self._data_history = deque(maxlen=100)  # 保留最近100条数据用于分析

        # 统计信息
        self._frames_parsed = 0
        self._frames_error = 0
        self._start_time = 0.0

    def log(self, message: str):
        """日志记录"""
        prefix = "[R60ABD1Serial]"
        full_msg = f"{prefix} {message}"
        if self.log_callback:
            self.log_callback(full_msg)
        else:
            print(full_msg)

    def start(self) -> bool:
        """启动雷达串口读取线程"""
        if self._running:
            self.log("⚠️ 雷达串口客户端已在运行")
            return True

        try:
            self._serial = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.1  # 非阻塞读取，100ms超时
            )
            self.log(f"✅ 串口已打开: {self.port} @ {self.baudrate}bps")
        except serial.SerialException as e:
            self.log(f"❌ 无法打开串口 {self.port}: {e}")
            self.log("💡 提示: 树莓派需先启用串口 (sudo raspi-config -> Interfacing Options -> Serial)")
            self.log("💡 提示: 检查设备是否存在: ls -la /dev/tty*")
            return False
        except Exception as e:
            self.log(f"❌ 串口初始化失败: {e}")
            return False

        self._running = True
        self._start_time = time.time()

        # 启动查询线程：雷达不会主动上报，必须定期发送查询
        self._query_thread = threading.Thread(
            target=self._query_loop,
            daemon=True,
            name="R60ABD1QueryThread"
        )
        self._query_thread.start()

        self._thread = threading.Thread(
            target=self._read_loop,
            daemon=True,
            name="R60ABD1SerialThread"
        )
        self._thread.start()
        self.log("✅ R60ABD1 雷达串口读取线程已启动")
        return True

    def _query_loop(self):
        """定时查询线程：雷达不会主动上报，必须定期发送查询命令"""
        log_path = _radar_log_path()
        os.makedirs(os.path.dirname(log_path), exist_ok=True)

        query_frames = [
            (0x80, 0x81, bytes([0x0F])),  # 存在信息
            (0x80, 0x84, bytes([0x0F])),  # 人体距离
            (0x81, 0x82, bytes([0x0F])),  # 呼吸数值
            (0x85, 0x82, bytes([0x0F])),  # 心率数值
        ]

        # 等待串口稳定
        time.sleep(0.5)

        while self._running:
            try:
                if self._serial and self._serial.is_open:
                    for control, command, data in query_frames:
                        frame = self._build_command_frame(control, command, data)
                        self._serial.write(frame)
                        time.sleep(0.05)

                    # 每 1 秒查询一轮
                    time.sleep(1.0)
                else:
                    time.sleep(0.5)
            except Exception as e:
                # 查询异常不中断，继续下一轮
                time.sleep(1.0)

    def _log_detection(self, data_dict: dict):
        """记录探测结果到固定日志文件"""
        log_path = _radar_log_path()
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        presence = data_dict.get("presence", "-")
        distance = data_dict.get("distance", "-")
        hr = data_dict.get("heart_rate", "-")
        br = data_dict.get("breath_rate", "-")
        motion = data_dict.get("motion_status", "-")
        line = f"[{ts}] 存在:{presence} 距离:{distance}cm 心率:{hr} 呼吸:{br} 运动:{motion}\n"
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line)

    def stop(self):
        """停止雷达串口读取线程"""
        self._running = False
        if self._query_thread:
            self._query_thread.join(timeout=2)
            self._query_thread = None
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None

        if self._serial and self._serial.is_open:
            self._serial.close()

        duration = time.time() - self._start_time if self._start_time else 0
        self.log(f"🛑 R60ABD1 雷达串口已停止 (运行 {duration:.1f}s, "
                 f"解析 {self._frames_parsed} 帧, 错误 {self._frames_error} 帧)")

    def is_running(self) -> bool:
        """检查是否正在运行"""
        return self._running

    def get_latest_data(self) -> RadarSensorData:
        """获取最新的雷达数据（线程安全）"""
        with self._data_lock:
            return self._latest_data

    def get_data_history(self) -> list:
        """获取数据历史"""
        with self._data_lock:
            return list(self._data_history)

    def get_stats(self) -> Dict:
        """获取统计信息"""
        duration = time.time() - self._start_time if self._start_time else 0
        return {
            "running": self._running,
            "port": self.port,
            "baudrate": self.baudrate,
            "frames_parsed": self._frames_parsed,
            "frames_error": self._frames_error,
            "run_duration_sec": duration,
            "fps": self._frames_parsed / duration if duration > 0 else 0
        }

    def _read_loop(self):
        """串口读取主循环"""
        self.log("🔄 进入雷达数据读取循环...")
        while self._running:
            try:
                if self._serial and self._serial.is_open:
                    available = self._serial.in_waiting
                    if available > 0:
                        data = self._serial.read(available)
                        self._read_buffer.extend(data)
                        self._process_buffer()
                    else:
                        time.sleep(0.01)
                else:
                    time.sleep(0.1)
            except serial.SerialException as e:
                self.log(f"❌ 串口读取异常: {e}")
                time.sleep(1)
            except Exception as e:
                self.log(f"❌ 读取循环异常: {e}")
                time.sleep(0.5)

    def _process_buffer(self):
        """处理接收缓冲区，解析数据帧"""
        while True:
            # 查找帧头
            header_idx = self._read_buffer.find(self.FRAME_HEADER)
            if header_idx < 0:
                # 保留最后1字节（可能与下一个帧头拼接）
                if len(self._read_buffer) > 1:
                    self._read_buffer = self._read_buffer[-1:]
                break

            # 丢弃帧头前的数据
            if header_idx > 0:
                self._read_buffer = self._read_buffer[header_idx:]

            # 至少需要: 帧头(2) + 控制字(1) + 命令字(1) + 数据长度(2) + 数据(n) + 校验(1) + 帧尾(2)
            # 最小帧长度 = 2 + 1 + 1 + 2 + 0 + 1 + 2 = 9
            if len(self._read_buffer) < 9:
                break

            # 解析数据长度 (2 Byte, 大端序)
            data_len = (self._read_buffer[4] << 8) | self._read_buffer[5]
            frame_len = 2 + 1 + 1 + 2 + data_len + 1 + 2

            if len(self._read_buffer) < frame_len:
                break

            # 提取完整帧
            frame = bytes(self._read_buffer[:frame_len])
            self._read_buffer = self._read_buffer[frame_len:]

            # 验证帧尾
            if frame[-2:] != self.FRAME_TAIL:
                self._frames_error += 1
                continue

            # 验证校验和（包含帧头 0x53 0x59）
            calc_checksum = self._calc_checksum(frame[:-3])
            recv_checksum = frame[-3]
            if calc_checksum != recv_checksum:
                self._frames_error += 1
                continue

            # 解析数据
            try:
                self._parse_frame(frame)
                self._frames_parsed += 1
            except Exception as e:
                self._frames_error += 1
                self.log(f"解析帧数据出错: {e}")

    @staticmethod
    def _calc_checksum(data: bytes) -> int:
        """计算校验和"""
        return sum(data) & 0xFF

    def _parse_frame(self, frame: bytes):
        """解析单个数据帧"""
        control = frame[2]
        command = frame[3]
        data_len = (frame[4] << 8) | frame[5]
        data = frame[6:6 + data_len]

        updated = False

        # 心跳包
        if control == self.CTRL_HEARTBEAT:
            if command == 0x01:
                pass  # 心跳保持连接即可

        # 系统初始化状态
        elif control == self.CTRL_SYSTEM:
            if command == 0x01 and data:
                self._latest_data.system_initialized = (data[0] == 0x01)
                updated = True

        # 雷达探测范围
        elif control == self.CTRL_RADAR_RANGE:
            if command == 0x07 and data:
                self._latest_data.radar_in_range = (data[0] == 0x01)
                updated = True

        # 人体存在检测
        elif control == self.CTRL_PRESENCE:
            updated = self._parse_presence_frame(command, data)

        # 呼吸监测
        elif control == self.CTRL_BREATH:
            updated = self._parse_breath_frame(command, data)

        # 心率监测
        elif control == self.CTRL_HEART_RATE:
            updated = self._parse_heart_rate_frame(command, data)

        # 睡眠监测
        elif control == self.CTRL_SLEEP:
            updated = self._parse_sleep_frame(command, data)

        if updated:
            self._latest_data.timestamp = time.time()
            with self._data_lock:
                self._data_history.append(self._latest_data.to_dict())

            # 记录到固定探测日志
            try:
                self._log_detection(self._latest_data.to_dict())
            except Exception:
                pass

            if self.data_callback:
                try:
                    self.data_callback(self._latest_data)
                except Exception as e:
                    self.log(f"数据回调出错: {e}")

    def _parse_presence_frame(self, command: int, data: bytes) -> bool:
        """解析人体存在检测帧 (R60ABD1-H 查询回复模式)"""
        # 查询回复模式下命令字与查询命令字相同 (0x81/0x82/0x84)
        if command == 0x81 and data:  # 存在信息
            self._latest_data.presence_status = data[0]
            return True
        elif command == 0x82 and data:  # 运动信息
            self._latest_data.motion_status = data[0]
            return True
        elif command == 0x83 and data:  # 体动参数
            self._latest_data.movement_parameter = data[0]
            return True
        elif command == 0x84 and len(data) >= 2:  # 人体距离
            self._latest_data.human_distance = (data[0] << 8) | data[1]
            return True
        elif command == 0x85 and len(data) == 6:  # 人体方位
            self._latest_data.human_position_x = self._parse_signed_16bit(data[0], data[1])
            self._latest_data.human_position_y = self._parse_signed_16bit(data[2], data[3])
            self._latest_data.human_position_z = self._parse_signed_16bit(data[4], data[5])
            return True
        # 兼容主动上报模式 (旧协议)
        elif command == 0x01 and data:
            self._latest_data.presence_status = data[0]
            return True
        elif command == 0x02 and data:
            self._latest_data.motion_status = data[0]
            return True
        elif command == 0x03 and data:
            self._latest_data.movement_parameter = data[0]
            return True
        elif command == 0x04 and len(data) >= 2:
            self._latest_data.human_distance = (data[0] << 8) | data[1]
            return True
        elif command == 0x05 and len(data) == 6:
            self._latest_data.human_position_x = self._parse_signed_16bit(data[0], data[1])
            self._latest_data.human_position_y = self._parse_signed_16bit(data[2], data[3])
            self._latest_data.human_position_z = self._parse_signed_16bit(data[4], data[5])
            return True
        return False

    def _parse_breath_frame(self, command: int, data: bytes) -> bool:
        """解析呼吸监测帧 (R60ABD1-H 查询回复模式)"""
        # 查询回复模式下命令字为 0x82
        if command == 0x82 and data:  # 呼吸数值
            self._latest_data.breath_value = data[0]
            return True
        elif command == 0x81 and data:  # 呼吸状态
            self._latest_data.breath_status = data[0]
            return True
        elif command == 0x85 and len(data) == 5:  # 呼吸波形
            self._latest_data.breath_waveform = list(data)
            return True
        # 兼容主动上报模式 (旧协议)
        elif command == 0x01 and data:
            self._latest_data.breath_status = data[0]
            return True
        elif command == 0x02 and data:
            self._latest_data.breath_value = data[0]
            return True
        elif command == 0x05 and len(data) == 5:
            self._latest_data.breath_waveform = list(data)
            return True
        return False

    def _parse_heart_rate_frame(self, command: int, data: bytes) -> bool:
        """解析心率监测帧 (R60ABD1-H 查询回复模式)"""
        # 查询回复模式下命令字为 0x82
        if command == 0x82 and data:  # 心率数值
            self._latest_data.heart_rate_value = data[0]
            return True
        elif command == 0x85 and len(data) == 5:  # 心率波形
            self._latest_data.heart_rate_waveform = list(data)
            return True
        # 兼容主动上报模式 (旧协议)
        elif command == 0x02 and data:
            self._latest_data.heart_rate_value = data[0]
            return True
        elif command == 0x05 and len(data) == 5:
            self._latest_data.heart_rate_waveform = list(data)
            return True
        return False

    def _parse_sleep_frame(self, command: int, data: bytes) -> bool:
        """解析睡眠监测帧"""
        if command == 0x01 and data:  # 入床/离床状态
            self._latest_data.bed_status = data[0]
            return True
        elif command == 0x02 and data:  # 睡眠状态
            self._latest_data.sleep_status = data[0]
            return True
        elif command == 0x03 and len(data) >= 2:  # 清醒时长
            self._latest_data.awake_duration = (data[0] << 8) | data[1]
            return True
        elif command == 0x04 and len(data) >= 2:  # 浅睡时长
            self._latest_data.light_sleep_duration = (data[0] << 8) | data[1]
            return True
        elif command == 0x05 and len(data) >= 2:  # 深睡时长
            self._latest_data.deep_sleep_duration = (data[0] << 8) | data[1]
            return True
        elif command == 0x06 and data:  # 睡眠质量评分
            self._latest_data.sleep_quality_score = data[0]
            return True
        elif command == 0x0C and len(data) == 8:  # 睡眠综合状态
            self._latest_data.sleep_comprehensive = {
                "presence": data[0],
                "sleep_status": data[1],
                "avg_breath": data[2],
                "avg_heart_rate": data[3],
                "turnover_count": data[4],
                "large_movement_ratio": data[5],
                "small_movement_ratio": data[6],
                "apnea_count": data[7]
            }
            return True
        return False

    @staticmethod
    def _parse_signed_16bit(high: int, low: int) -> int:
        """解析有符号16位整数"""
        val = (high << 8) | low
        if val & 0x8000:
            val -= 0x10000
        return val

    def send_query_command(self, control: int, command: int, data: bytes = b"") -> bool:
        """
        发送主动查询/设置命令到雷达

        Args:
            control: 控制字
            command: 命令字
            data: 附加数据

        Returns:
            是否发送成功
        """
        if not self._serial or not self._serial.is_open:
            self.log("串口未打开，无法发送命令")
            return False

        try:
            frame = self._build_command_frame(control, command, data)
            self._serial.write(frame)
            return True
        except Exception as e:
            self.log(f"发送命令失败: {e}")
            return False

    def _build_command_frame(self, control: int, command: int, data: bytes) -> bytes:
        """构建命令帧"""
        data_len = len(data)
        frame_body = bytes([control, command, (data_len >> 8) & 0xFF, data_len & 0xFF]) + data
        checksum = self._calc_checksum(self.FRAME_HEADER + frame_body)
        return self.FRAME_HEADER + frame_body + bytes([checksum]) + self.FRAME_TAIL

    def query_presence_status(self) -> bool:
        """主动查询存在状态"""
        return self.send_query_command(0x80, 0x01)

    def query_human_distance(self) -> bool:
        """主动查询人体距离"""
        return self.send_query_command(0x80, 0x04)

    def query_heart_rate(self) -> bool:
        """主动查询心率"""
        return self.send_query_command(0x85, 0x02)

    def query_breath_value(self) -> bool:
        """主动查询呼吸数值"""
        return self.send_query_command(0x81, 0x02)


# ============================================
# 兼容层: RadarSerialDataClient
# 保持与原有 RadarDataClient 接口兼容
# ============================================

class RadarSerialDataClient:
    """
    雷达串口数据客户端 (兼容层)
    封装 R60ABD1SerialClient 以兼容原有 RadarDataClient 的接口
    """

    def __init__(self,
                 port: str = "/dev/ttyAMA0",
                 baudrate: int = 115200,
                 log_callback=None,
                 data_callback=None):
        """
        初始化雷达串口数据客户端

        Args:
            port: 串口设备路径
            baudrate: 波特率
            log_callback: 日志回调函数
            data_callback: 数据更新回调函数 (接收字典格式数据)
        """
        self.log_callback = log_callback
        self._user_data_callback = data_callback

        # 内部使用 R60ABD1SerialClient
        self._serial_client = R60ABD1SerialClient(
            port=port,
            baudrate=baudrate,
            log_callback=log_callback,
            data_callback=self._on_radar_data
        )

        self._last_dict_data: Optional[Dict] = None
        self._data_lock = threading.Lock()

    def _on_radar_data(self, data: RadarSensorData):
        """内部数据回调，转换为字典格式"""
        dict_data = data.to_dict()
        with self._data_lock:
            self._last_dict_data = dict_data

        if self._user_data_callback:
            self._user_data_callback(dict_data)

    def log(self, message: str):
        """日志记录"""
        prefix = "[RadarSerialDataClient]"
        if self.log_callback:
            self.log_callback(f"{prefix} {message}")
        else:
            print(f"{prefix} {message}")

    def start(self):
        """启动数据获取"""
        success = self._serial_client.start()
        if success:
            self.log(f"✅ 毫米波雷达串口数据客户端已启动 ({self._serial_client.port})")
        else:
            self.log("❌ 毫米波雷达串口启动失败，请检查硬件连接")
        return success

    def stop(self):
        """停止数据获取"""
        self._serial_client.stop()
        self.log("毫米波雷达串口数据客户端已停止")

    def is_running(self) -> bool:
        """检查是否正在运行"""
        return self._serial_client.is_running()

    def get_last_data(self) -> Optional[Dict]:
        """获取最后一次的数据（兼容原有接口）"""
        with self._data_lock:
            return self._last_dict_data

    def set_update_interval(self, interval: int):
        """设置更新间隔（串口模式下无实际作用，仅保留兼容接口）"""
        self.log(f"串口模式下更新间隔由雷达主动上报决定，忽略设置为 {interval} 秒")

    def get_sensor_data(self) -> Optional[RadarSensorData]:
        """获取原始传感器数据对象"""
        return self._serial_client.get_latest_data()

    def get_stats(self) -> Dict:
        """获取串口统计信息"""
        return self._serial_client.get_stats()

    def send_command(self, control: int, command: int, data: bytes = b"") -> bool:
        """发送原始命令到雷达"""
        return self._serial_client.send_query_command(control, command, data)


# ============================================
# 测试入口
# ============================================

def main() -> int:
    parser = argparse.ArgumentParser(description="R60ABD1 毫米波雷达串口可用性测试")
    parser.add_argument("--port", action="append", default=[], help="指定串口路径，可重复传入")
    parser.add_argument("--baudrate", type=int, default=115200, help="串口波特率")
    parser.add_argument("--duration", type=float, default=8.0, help="每个串口最多测试秒数；<=0 表示持续运行")
    parser.add_argument("--report-interval", type=float, default=1.0, help="统计输出间隔秒数")
    parser.add_argument("--stop-on-data", action="store_true", default=True, help="解析到第一批雷达帧后停止测试")
    args = parser.parse_args()

    print("=" * 60)
    print("R60ABD1 毫米波雷达串口测试")
    print("=" * 60)
    print(f"波特率: {args.baudrate}")
    print(f"单端口测试时长: {'持续运行' if args.duration <= 0 else str(args.duration) + 's'}")
    print("=" * 60)

    ports_to_try = discover_serial_ports(args.port)
    if not ports_to_try:
        print("\n无法发现任何串口设备，请检查系统串口是否启用、USB 转串口是否接入。")
        return 1

    print("候选串口:")
    for port in ports_to_try:
        print(f"  - {port}")

    opened_ports: list[str] = []
    last_stats: Dict = {}

    def on_data(data: Dict):
        print(f"\n[数据更新] 心率={data.get('heart_rate')} 呼吸={data.get('breath_rate')} "
              f"距离={data.get('distance')}cm 存在={data.get('presence')} "
              f"运动={data.get('motion_status')}")

    def on_log(msg: str):
        print(f"[LOG] {msg}")

    for port in ports_to_try:
        print(f"\n尝试打开串口: {port}")
        client = RadarSerialDataClient(
            port=port,
            baudrate=args.baudrate,
            log_callback=on_log,
            data_callback=on_data,
        )
        if not client.start():
            continue

        opened_ports.append(port)
        start_at = time.time()
        data_seen = False
        try:
            while True:
                time.sleep(max(0.2, args.report_interval))
                stats = client.get_stats()
                last_stats = stats
                data_seen = stats.get("frames_parsed", 0) > 0
                print(f"[统计] port={port}, 运行中={stats['running']}, 已解析帧={stats['frames_parsed']}, "
                      f"错误帧={stats['frames_error']}, FPS={stats['fps']:.2f}")
                if data_seen and args.stop_on_data:
                    print(f"\nOK: 串口 {port} 已解析到雷达数据帧。")
                    return 0
                if args.duration > 0 and time.time() - start_at >= args.duration:
                    break
        except KeyboardInterrupt:
            print("\n用户中断，正在停止...")
            return 130
        finally:
            client.stop()

        print(f"串口 {port} 可打开，但在测试时间内没有解析到雷达数据帧，继续尝试下一个端口。")

    if opened_ports:
        print("\nFAIL: 有串口可打开，但没有任何端口解析到 R60ABD1 数据帧。")
        print(f"已打开端口: {opened_ports}")
        print(f"最后统计: {last_stats}")
        return 2

    print("\nFAIL: 无法打开任何候选串口，请检查权限、串口占用和硬件接线。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
