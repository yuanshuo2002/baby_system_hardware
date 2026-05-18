#!/usr/bin/env python3
"""
测试GUI是否可以正常显示
"""

import customtkinter as ctk

# 设置为浅色模式
ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")

class TestApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Test GUI")
        self.geometry("400x300")

        # 创建一个简单的按钮
        self.button = ctk.CTkButton(self, text="测试按钮", command=self.on_button_click)
        self.button.pack(pady=20)

        # 创建一个标签显示消息
        self.label = ctk.CTkLabel(self, text="GUI测试中...")
        self.label.pack(pady=10)

    def on_button_click(self):
        self.label.configure(text="按钮被点击了！")

if __name__ == "__main__":
    print("启动GUI测试...")
    app = TestApp()
    print("GUI创建成功，开始主循环...")
    app.mainloop()