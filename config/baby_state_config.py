# -*- coding: utf-8 -*-
"""
婴儿状态配置模块
定义9种婴儿状态的音频内容和推送消息模板
"""

class BabyStateConfig:
    """婴儿状态配置类"""
    
    # 状态定义
    STATES = {
        "deep_sleep": {
            "name": "熟睡",
            "emoji": "😴",
            "audio": {
                "type": "tts",
                "text": "宝宝正在熟睡，睡得很香甜呢",
                "volume": 0.4
            },
            "notification": {
                "enabled": False,
                "type": "wechat",
                "message": "宝宝正在熟睡中",
                "severity": "info"
            }
        },
        
        "side_tummy_sleep": {
            "name": "侧睡趴睡",
            "emoji": "🛌",
            "audio": {
                "type": "tts",
                "text": "宝宝正在侧睡或趴睡，请注意观察呼吸情况",
                "volume": 0.5
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝正在侧睡或趴睡，请注意观察",
                "severity": "info"
            }
        },
        
        "just_wake_up": {
            "name": "刚睡醒",
            "emoji": "🌅",
            "audio": {
                "type": "tts",
                "text": "宝宝刚睡醒，早上好呀小宝贝",
                "volume": 0.6
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝刚睡醒了",
                "severity": "info"
            }
        },
        
        "sit_up": {
            "name": "坐起",
            "emoji": "🧘",
            "audio": {
                "type": "tts",
                "text": "宝宝坐起来了，真棒，越来越厉害了",
                "volume": 0.6
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝坐起来了",
                "severity": "info"
            }
        },
        
        "roll_over": {
            "name": "翻身",
            "emoji": "🔄",
            "audio": {
                "type": "tts",
                "text": "宝宝翻身了，运动能力越来越强了",
                "volume": 0.6
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝翻身了",
                "severity": "info"
            }
        },
        
        "stand_up": {
            "name": "站立",
            "emoji": "🧍",
            "audio": {
                "type": "tts",
                "text": "宝宝站起来了，太棒了，要小心别摔倒哦",
                "volume": 0.6
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝站起来了",
                "severity": "info"
            }
        },
        
        "happy_play": {
            "name": "高兴玩耍",
            "emoji": "�",
            "audio": {
                "type": "tts",
                "text": "宝宝玩得好开心呀，真可爱",
                "volume": 0.5
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝正在高兴地玩耍",
                "severity": "info"
            }
        },
        
        "crying": {
            "name": "哭闹",
            "emoji": "😭",
            "audio": {
                "type": "tts",
                "text": "宝宝哭了，需要安抚一下",
                "volume": 0.7,
                "repeat": True
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "宝宝正在哭闹，需要关注",
                "severity": "moderate"
            }
        },
        
        "danger_action": {
            "name": "危险动作",
            "emoji": "⚠️",
            "audio": {
                "type": "tts",
                "text": "检测到危险动作，请立即查看宝宝情况",
                "volume": 0.8,
                "repeat": True
            },
            "notification": {
                "enabled": True,
                "type": "wechat",
                "message": "检测到宝宝有危险动作，请立即查看",
                "severity": "danger"
            }
        }
    }
    
    @classmethod
    def get_state_config(cls, state_id: str) -> dict:
        """获取指定状态的配置"""
        return cls.STATES.get(state_id, {})
    
    @classmethod
    def get_all_states(cls) -> list:
        """获取所有状态ID列表"""
        return list(cls.STATES.keys())
    
    @classmethod
    def get_audio_config(cls, state_id: str) -> dict:
        """获取指定状态的音频配置"""
        state = cls.get_state_config(state_id)
        return state.get("audio", {})
    
    @classmethod
    def get_notification_config(cls, state_id: str) -> dict:
        """获取指定状态的推送配置"""
        state = cls.get_state_config(state_id)
        return state.get("notification", {})
    
    @classmethod
    def should_notify(cls, state_id: str) -> bool:
        """判断是否需要发送推送"""
        notification = cls.get_notification_config(state_id)
        return notification.get("enabled", False)
