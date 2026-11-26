# KoroWeave

面向连续编织花瓶、容器与单壁曲面的 3D 打印路径工作台。

KoroWeave（原 Vase Studio）把 STL 的逐层截面转化为带有波形起伏和带间错位的连续外壁路径，提供参数调节、线材体积预览、检查、G-code 和切片任务包导出。当前版本为 **v0.8.3**，面向 Windows 64 位桌面使用。

*An offline Windows workbench for continuous woven vase toolpaths, with GPU preview, G-code replay, sliced .gcode.3mf export, and optional MCP integration.*

![KoroWeave v0.8.3 直观调节](docs/images/quick-texture.png)

项目代码采用 [AGPL-3.0](LICENSE)。第三方内容及 Windows 附件的分发资料状态见 [许可说明](LICENSE-STATUS.md)。

## 主要功能

- **直观控制条**：两种模式可选：分别调起伏＋全范围错位，或先联合计算再用镂空倾向条选择已测参数组合。疏密条和数字精调均保留；手动改条件会使计算失效。关于错位 cell、相位累积与透空度关系的详细研究见 [错位参数研究](docs/research/错位参数研究.md)。
- **镂空计算依据**：按需扫描起伏与错位，比较四个固定中央侧壁窗口的透明像素比例；支持取消、逐圈复核推荐项及JSON报告。它是离散候选中的名义投影比较，不是实物开孔率或连续全局最大值，需要OpenGL 3.3。
- **参数诊断**：输入框错误标记、点击定位、当前值与动态范围说明，路径报错显示层／圈号和 Z 高度。
- **编织纹理**：基础、进阶、精细三层设置，控制波形、单元数量、每带圈数、固定或相对起伏、错位渐变、顶部渐出与换带过渡。
- **OpenGL GPU 预览**：显示所有圈的名义线材体积，相机旋转、平移和缩放复用缓存几何；同时保留细线路径和软件兼容预览。
- **模型检查与有限修复**：诊断多轮廓、分叉、极小截面和承托风险，清理部分网格问题；修复候选变差时回滚，不覆盖原 STL。
- **打印配置**：提供 A1 mini / A1 / P2S × 0.4 / 0.8 mm × Generic PLA / Generic PETG / Bambu PLA Translucent 的 18 组厂商启动流程组合，以及温度、风扇、速度、流量倍率与体积流量限制。
- **三种导出**：实际运动指令 `.gcode`、保留原始轨迹的切片 `.gcode.3mf`、带配套源码和参数的 Grasshopper `.gh` 源文件包。
- **内置回放与动画**：按实际 G-code 逐步播放、路径渐显、自定义线色，内置支持 GIF 导出，并支持横版/竖版画幅、自定义宽高、短边清晰度及镜头设置（固定/环绕/推进均可独立叠加缓缓上移）；若本机装有外部 FFmpeg，可同时启用 MP4 导出。
- **可选 MCP**：让外部 Agent 读取模型、分析截面、填写已有参数、获取预览、校验和导出，共 12 个工具。

## 下载与使用

发布后，在本项目的 Releases 中下载 Windows 64 位便携包 **`KoroWeave-v0.8.3-windows-x64.zip`**。ZIP 内的程序目录为 `KoroWeave v0.8.3`。

1. 完整解压 ZIP，保留整个文件夹及其中的 `程序文件`。
2. 双击 `启动 KoroWeave.exe`，无需另装 Python。
3. 打开 `使用说明.html`，按图文步骤操作；也可先点击工作台的「课程示例」。
4. 导入自己的 STL 时确认单位，再选择实际机型、喷嘴和材料。
5. 调整纹理，查看模型检查并校验参数，然后选择导出格式。

课程示例有独立的相对起伏预设；课程按钮会同时恢复 P2S / 0.4 mm / PETG 工艺。用于实际打印前，应重新选择自己的设备与材料。初始参数和课程预设都不代表其他模型的通用工艺。

## G-code 与切片任务包

| 格式 | 保存内容 | 在 Bambu Studio 中的用途 |
|---|---|---|
| `.gcode` | 实际运动、挤出和工艺指令 | 独立轨迹检查或设备支持的裸 G-code 流程 |
| `.gcode.3mf` | 同一份 G-code 加盘、设备、材料、缩略图和校验 | 文件 → 打开，直接预览；右上菜单选择发送，再选择打印机 |

切片任务包保留原始编织路径，无需重新切片；要调整走线，请回工作台修改并重新导出。模型网格 3MF 导出已移除。任务包支持 A1 mini / A1 / P2S × 0.4 / 0.8 mm × Generic PLA / Generic PETG / Bambu PLA Translucent，共 18 组；请始终选择实际机型和材料。

连续性检查针对工作台生成的模型外壁段；机器准备、清洗、校准与收尾有各自的动作。多个并列外轮廓、分叉或无法形成闭合截面的模型不适用于当前连续单线路径。

## 从源码运行

当前开发与便携包验证基于 **Windows 64 位、Python 3.9**。使用带 Tkinter 的 Python 环境；尚未声明其他操作系统的桌面兼容性。GPU 预览需要支持 OpenGL 3.3 的驱动和运行环境，不可用时会显示软件兼容状态。

在仓库根目录执行以下 PowerShell 命令：

```powershell
py -3.9 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r source/requirements.txt
.\.venv\Scripts\python.exe source/run.py
```

运行依赖由 `source/requirements.txt` 管理：NumPy、Pillow、ModernGL、glcontext，以及可选的 `imageio-ffmpeg`（仅用于源码运行时的 MP4 动画导出）。首次安装依赖可能需要网络；依赖就绪后，模型计算、预览、导出、回放和动画均可离线运行。

## MCP / Agent 接入

工作台本身不需要 AI、API Key 或云端模型服务。MCP 是可选的本地接口，外部客户端是否联网由该客户端决定。

便携版在主窗口点击「MCP / Agent 接入」，复制当前安装位置对应的 stdio 配置。源码入口为：

```powershell
.\.venv\Scripts\python.exe source/run.py --mcp
```

MCP 调用同一套计算与校验引擎，支持当前已有参数；它不会直接执行任意 AI 数学代码，也不会发送打印任务。多个工作台同时运行时，按模型身份和 `session_id` 选择目标。完整说明见 [MCP 接入说明](docs/MCP接入说明.md)。

## 构建便携包

便携版采用 PyInstaller 构建，运行环境与 MCP 控制台入口一同分发。

在 Windows 上，使用与上面相同的虚拟环境：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe build_release.py
```

输出位于 `dist/KoroWeave v0.8.3/`，包含窗口程序、MCP 控制台、必要运行资源及离线文档。移动或压缩时保留整个目录。构建脚本相对仓库位置工作，不需要作者电脑上的目录；构建环境会记录在生成包中。

`requirements-build.txt` 固定便携包构建使用的依赖版本（不包含 FFmpeg 或 `imageio-ffmpeg`，GIF 开箱即用，MP4 可选调用本机 `ffmpeg.exe`）。该步骤不保证不同机器生成的 EXE 逐字节一致。

运行测试与可选桌面检查见 [CONTRIBUTING.md](CONTRIBUTING.md)。当前 CI 只运行测试，不自动公开发布二进制。

## 使用范围与验证

预览显示名义几何，承托辅助比较相邻圈的 XY 投影，可选择最多 15% 的轻度减速。它们不模拟材料重力下垂、粘附、热变形或喷嘴碰撞，也不替代固件的振动补偿与流量动态校准。

厂商启动模板中的校准请求还取决于机型、固件和打印任务开关。当前版本的检查覆盖软件与路径几何，不代表 18 组预设已经逐组完成实机打印验证。GH 导出不要求安装 Rhino；在 Grasshopper 中重算需要对应的 Rhino / Grasshopper、GhPython 和 Python / NumPy 环境，实际组件求解尚未验证。

## 许可与第三方来源

项目维护者已确认初始代码和课程模型及对应示例文件的公开分发授权，并选择项目代码采用 **AGPL-3.0**。使用、修改、分发及提供相关网络服务时，请遵守根 [LICENSE](LICENSE)；第三方内容继续适用原许可。

本项目涉及 Bambu Studio 机型/材料配置，以及 Python、NumPy、Pillow、ModernGL、glcontext、PyInstaller 等组件，分别适用各自许可。完整索引见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。源码仓库与 Windows 便携包均不捆绑 FFmpeg 二进制文件。

## v0.8.3 更新要点

- **切片任务包兼容**：导出 `.gcode.3mf` 后可在 Bambu Studio 中直接显示原始编织轨迹并进入发送选择窗口，无需重新切片；模型网格 3MF 导出已移除，主页面与 MCP 统一为切片任务包。
- **G-code 格式与耗材 presets**：按 Bambu Studio 原生头/配置/执行区组织英文 ASCII 输出，厂商准备/校准/收尾加入 `FEATURE: Custom` 修复热床边界误判；新增 **Bambu PLA Translucent**（`GFA17`）独立预设，覆盖 3 机型 × 2 喷嘴 × 3 耗材共 18 组组合。
- **完整版本记录**：详见 [v0.8.3 更新说明](RELEASE-v0.8.3.md) 与 [v0.8.2 更新说明](RELEASE-v0.8.2.md)。
