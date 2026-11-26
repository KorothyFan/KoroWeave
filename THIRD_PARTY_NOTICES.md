# 第三方与来源说明

本索引对应 **v0.8.3** 的源码与构建整理副本。项目代码采用根 `LICENSE` 的 AGPL-3.0；第三方文件继续适用原作者的许可。

## 初始代码与课程资产

项目在初始程序基础上继续开发。项目维护者已确认取得初始代码和课程模型 `source/示例模型/敞口容器3.stl` 及对应示例文件的公开分发同意，并选择项目代码采用 AGPL-3.0。文件原有署名和第三方许可继续保留。

## Bambu Studio 配置

- 上游：<https://github.com/bambulab/BambuStudio>
- 固定提交：`56a57d00a591360cf41bf21383915ee5bf357be5`
- 文件范围：`source/vase_studio/machine_presets/official/` 的机型、耗材及启动配置。
- 原始来源、文件 SHA-256、许可原文：同目录上级的 `manifest.json` 和 `LICENSE.BambuStudio`。
- 许可文本也保存在 `LICENSES/AGPL-3.0.BambuStudio.txt`。
- 适配说明见 `source/vase_studio/machine_presets/README.md` 与 `machine_start.py`；官方原始 JSON 保持原样，解释与温度等待保护由本项目实现。

这些配置按原上游 AGPL 条款保留，项目根许可不替换它们的来源说明。

## 运行依赖及构建运行时

| 组件 | v0.8.3 便携构建使用版本 | 许可与保存位置 |
|---|---|---|
| Python | 3.9.12 | PSF 等完整综合许可：`LICENSES/Python-LICENSE.txt` |
| Tcl / Tk | 随 Windows Python | `LICENSES/Tcl-license.terms`、`Tk-license.terms` |
| NumPy | 2.0.2 | BSD 及随 wheel 链接库条款；Windows 包 `程序文件/numpy-2.0.2.dist-info/LICENSE.txt` |
| Pillow | 11.2.1 | MIT-CMU 及随 wheel 库条款；Windows 包 `程序文件/pillow-11.2.1.dist-info/licenses/LICENSE` |
| ModernGL | 5.13.0 | MIT：`LICENSES/moderngl-LICENSE.txt` |
| glcontext | 3.1.0 | MIT：`LICENSES/glcontext-LICENSE.txt` |
| PyInstaller | 6.22.3 | GPL 与 bootloader exception、runtime hooks 的 Apache 条款：`LICENSES/PyInstaller-COPYING.txt` |

NumPy、Pillow 的完整 wheel 许可通过构建脚本的 `copy_metadata()` 保留；不要只摘录开头而遗漏综合许可中链接库的条款。`imageio-ffmpeg`（BSD-2-Clause）仅列为 `source/requirements.txt` 中的可选源码运行依赖，不包含在 Windows 便携构建依赖或打包产物中。源码安装依赖时，以实际安装版本随附许可为准。

PyInstaller 的 bootloader exception 允许与其他程序组合分发，不表示整个应用因此自动采用 GPL。该工具嵌入的 runtime hooks 的版权及许可通知保留在完整 COPYING 中，构建脚本也会把该文件加入程序许可目录。

## FFmpeg（外部可选）

GIF 路径动画由内置的 Pillow 直接导出，不依赖 FFmpeg。无论是公开源码仓库还是 **Windows 便携包 ZIP，均不捆绑任何 FFmpeg 二进制文件**。

如需导出 MP4 动画，工作台会在本机查找外部 FFmpeg 可执行文件（按 `VASE_FFMPEG_EXE` / `IMAGEIO_FFMPEG_EXE` 环境变量、程序目录内的 `ffmpeg.exe`、系统 `PATH` 的顺序；仅在非打包源码运行时才会回退检查可选的 `imageio-ffmpeg`）。用户自行安装与使用的外部 FFmpeg 适用其自身许可证（通常为 GPL 或 LGPL）。
