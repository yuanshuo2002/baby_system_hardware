# Porcupine 唤醒词模型目录

把 Picovoice Console 生成的 `.ppn` 文件放在这里。

当前默认配置引用：

```text
keywords/xiaobao_zh_raspberry-pi.ppn
```

注意：

- 中文自定义唤醒词无法只靠文本配置生成，必须从 Picovoice Console 下载对应平台的 `.ppn`。
- 树莓派请选择 Raspberry Pi/Linux 对应平台。
- Windows 本地测试请选择 Windows 对应平台，并在 `config/wake_words.json` 中修改路径。
