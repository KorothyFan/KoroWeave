# KoroWeave v0.8.3

本版（原 Vase Studio）解决编织 G-code 在 Bambu Studio 中的切片任务包兼容问题。导出 `.gcode.3mf` 后可直接显示原始路径，并进入发送到打印机存储的选择窗口，无需重新切片。

## 新增与修复

- 补齐原生识别标记、盘与 G-code 关系、设备与耗材档案、缩略图、MD5 校验；原始 G-code 逐字节保留。
- 厂商清料、校准和收尾增加 `FEATURE: Custom` 类型注释，修复热床边界误判，实际运动指令保持一致。
- 移除模型网格 3MF 导出。主页面和 MCP 统一为切片任务包，`export_3mf` 的 kind 默认且仅支持 `sliced`；G-code 和 GH 保留。
- 任务包支持内置回放，离线使用说明和版本记录同步更新。

## 下载

Windows x64：`KoroWeave-v0.8.3-windows-x64.zip`；源码：`KoroWeave-v0.8.3-source.zip`；校验：`SHA256SUMS.txt`。

完整解压后运行 `KoroWeave v0.8.3/启动 KoroWeave.exe`，无需另装 Python。已有文件需要重新导出以使用新格式。便携包不捆绑 GPL FFmpeg 二进制：内置 GIF 动画导出开箱即用；如需 MP4 导出，可将外部 `ffmpeg.exe` 放入程序目录、加入系统 `PATH` 或设置 `VASE_FFMPEG_EXE`。

## 验证范围

支持 A1 mini / A1 / P2S × 0.4 / 0.8 mm × Generic PLA / Generic PETG / Bambu PLA Translucent，共 18 组档案。打包器使用实际所选身份，不能借用其他设备预设。

本机 Bambu Studio 02.09.01.70 验证 A1 mini / 0.4 mm / GFA17 的490圈路径预览和实际点击发送后的打印机选择窗口；用户反馈可正常发送。18组通过离线包结构与原始指令检查，其他设备尚未逐机打印验证。几何预览不模拟实际下垂、冷却和粘接。

继承 v0.8.2 的纹理控制、镂空计算、动画画幅与材料预设；v0.9.0 的增强模型修复等计划继续保留。
