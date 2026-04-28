# 本地音乐目录

把树莓派本地歌曲放在以下目录：

- `music/sleep/`：睡眠、安抚、白噪音
- `music/play/`：玩耍、儿歌、活泼音乐
- `music/learn/`：学习、故事、认知启蒙

文件路径在项目根目录的 `music_manifest.json` 中维护。

## 如何添加基础音乐

可以直接复制到对应目录：

- 睡眠音乐：复制到 `music/sleep/`
- 玩耍音乐：复制到 `music/play/`
- 学习音乐：复制到 `music/learn/`

复制完成后，运行本地音乐管理前端，点击“扫描目录并更新清单”，系统会把新增文件写入 `music_manifest.json`。

```bash
python scripts/music_manager_ui.py
```

也可以在前端里点击“导入本地音乐”，选择你拥有版权、已购买或获得授权的音乐文件，程序会自动复制到对应目录并更新清单。

后端播放逻辑只读取 `music_manifest.json`，不会硬编码添加用户歌曲。
