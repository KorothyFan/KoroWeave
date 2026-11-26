# KoroWeave v0.8.3 · 正式发布版 MCP / Agent 接入

本说明对应 v0.8.3 正式发布版。3MF 接口导出保留原始 G-code 的 .gcode.3mf，无需重新切片。

KoroWeave 提供标准 stdio MCP 接口，让用户自己的 Agent 分析真实 STL，计算并填写工作台里已经支持的基础、进阶、精细参数和打印配置。工作台本身不内置 AI，不要求 API Key，也不把模型上传给服务器。外部 Agent 是否联网、使用哪家模型，取决于用户自己的客户端设置。

## 1. 接入客户端

1. 解压完整发布包，双击根目录的 **启动 KoroWeave.exe**。
2. 点击主窗口底部 **MCP / Agent 接入**。
3. 点击 **复制 MCP 配置**，把配置加入支持本地 stdio MCP 的 Agent 客户端。
4. 在客户端启用或重新连接 `vase-studio`，确认可以读取工具列表。

弹窗会自动给出当前安装位置的绝对路径。配置示例如下，路径以实际复制结果为准：

```json
{
  "mcpServers": {
    "vase-studio": {
      "command": "C:\\Users\\你的用户名\\Desktop\\KoroWeave v0.8.3\\程序文件\\KoroWeave MCP.exe",
      "args": ["--mcp"]
    }
  }
}
```

不同客户端的设置页面可能不同；有些允许直接填写 command / args，有些允许导入上述 JSON。移动发布包后，需要重新复制配置。请保留整个 `程序文件` 目录；MCP 控制台程序与工作台共享其中的运行库。

源码开发时使用现有 Python 及项目依赖运行：`python C:\完整路径\source\run.py --mcp`。窗口版 EXE 不具备 stdio 管道，不能拿它代替 MCP 控制台入口。

## 2. 从模型到填写的顺序

推荐先手动选择实际机型、喷嘴、耗材、层高和线宽，再让 Agent 协助纹理计算。也可以明确授权 Agent 调整这些打印配置。

1. `get_profiles` 读取字段、单位、生效条件和 12 组默认打印组合。
2. `get_workbench_state` 读取当前完整参数与模型标识；`inspect_stl` 对同一模型按明确 `mm` 或 `cm` 分析截面。
3. 根据不同高度的周长、轮廓、细腰和几何检查计算候选参数。代表截面默认 12 个，可设 3～50 个；需要逐层元数据时用 `include_layer_table: true`。
4. `validate_parameters` 对候选执行工艺与真实完整路径校验。`valid: false` 时先修改，不应直接导出或填写。
5. `apply_parameters` 使用当前 `model_sha256` 与 `expected_revision` 原子填写；字段可部分提供，未提供的字段保留当前界面的值。
6. 用 `set_preview` 调整工作台视角和路径进度，或 `render_preview` 生成指定角度 PNG 交给 Agent 检视，再迭代参数。
7. 最终调用 `export_gcode` 或 `export_3mf` 写入新的文件名。G-code 与切片任务包均可用 `open_simulator` 回放；任务包在 Bambu Studio 直接预览并选择发送。

`inspect_stl`、`validate_parameters`、`render_preview`、`export_gcode`、`export_3mf` 都可在没有打开工作台时独立工作。实时读取、导入、填写、调整视图和打开回放需要工作台保持开启。

如果还没导入模型，可先 `get_workbench_state` 取得空工作台的 revision，再 `inspect_stl` 得到模型 SHA，使用 `load_model` 导入。它是异步操作；收到 `accepted: true` 后轮询状态，等 `busy: false` 再填写。导入后的模型错误会显示在检查结果里，导入成功不等于允许生成 G-code。

如果同时打开多个工作台，请先 `list_workbenches`，按模型路径与对应 `session_id` 选定目标工作台；不确定时先关闭本次不使用的工作台。不能只凭版本号决定写入目标。

## 3. 能填写什么

| 界面层级 | 字段 | 单位与意义 |
| --- | --- | --- |
| 基础 | `wave` | `triangle` / `sine` / `square` / `sawtooth` |
| 基础 | `n` | 一圈的纹理周期数量，整数 |
| 基础 | `band_rows` | 每带的圈数，整数；与层高不同 |
| 基础 | 当前模式的起伏 | `fixed` 使用 `amp`（名义 ±A，mm）；`relative` 使用 `amp_ratio`（比例）；`none` 保留原轮廓 |
| 基础 | `band_shift` | 相邻带的错位，cell；1 cell = 一个完整纹理周期 |
| 进阶 | `amp_mode` | `fixed` 固定毫米 / `relative` 随当地截面缩放 / `none` 保留轮廓 |
| 进阶 | `top_ramp_h` | 顶部起伏渐出高度，mm；不封顶 |
| 进阶 | `texture_frame` | `bed` 固定打印床 / `follow` 跟随截面 |
| 进阶 | `flat_h` / `ramp_h` | 容器的平壁 / 底部渐入高度，mm；通筒、单壁曲面界面值为 0 |
| 精细 | `band_shift_top` | 顶部错位，cell；`null` 关闭高度错位渐变 |
| 精细 | `blend_turns` | 换带的相位过渡圈程，0～1 |

**比例接口和界面百分数不同。** 例如 `amp_ratio: 0.03` 对应界面的 3%。当地基准半径取 `截面周长 / (2π)`；相对模式的起伏随这个半径缩放。`band_shift: 0.5` 表示半个周期，角度为 `360° × 0.5 / n`，不是固定毫米数，也不是把整个模型旋转 180°。接近半周期通常更容易形成明显交错，实际疏密还受线宽、层高、每带圈数、起伏和轮廓共同影响。

Agent 可改的打印白名单包括：机型、喷嘴、耗材、层高、线宽、流量倍率、三区喷嘴/热床温度、风扇、速度、过渡起止层、启动流程、自动调平/流量校准开关、连续走线、局部风险处理模式、每圈最短时间。`flow_multiplier: 1.0` 对应 100%，温度使用整数摄氏度，速度使用 mm/s。字段及边界以 `get_profiles` 为准；切换喷嘴或材料时应使用匹配的完整默认配置起步，随后校验。

独立引擎采用统一的初始纹理方案：`n=14`、`band_rows=3`、`wave="triangle"`、`amp_mode="fixed"`、`amp=1.9`、`band_shift=0.57`、`texture_frame="bed"`、`top_ramp_h=0`、`blend_turns=0`、`band_shift_top=null`。容器的平壁/渐入仍按模型给值，通筒或单壁为 0。这是候选起点，不能跳过实际路径校验。

课程按钮使用独立已校验预设：相对 3.5%、错位 0.50、跟随截面、顶部渐出 2 mm，并完整恢复 P2S / 0.4 mm / PETG、线宽 0.42 mm、圈高 0.20 mm。实际打印前应改选用户自己的真实设备组合。原课程模型套用固定 1.9 mm 会被回折检查阻断。需要与界面一致时始终传当前完整状态，不要仅凭默认值推断课程参数。

打印工艺默认与初始纹理方案分开设置：0.2 / 0.4 / 0.6 / 0.8 mm 喷嘴的默认线宽为 0.22 / 0.42 / 0.62 / 0.82 mm，普通范围为喷嘴的 75%～150%，且线宽大于圈高。独立工具按所选机型、喷嘴、材料推导默认；想保留已有配置时应传入完整状态。`flow_multiplier` 范围为 0.001～3，即 0.1%～300%；PETG 基础 0.95 乘用户倍率一次。E、体积流量和速度上限共用圆角矩形面积 `w*h-(1-pi/4)*h*h`；A1 / A1 mini 的 PETG 上限为 8 mm³/s，P2S 保守为 10 mm³/s。

普通默认 `trans_start=2, trans_end=3`，`fan.first=fan.mid=0`；`fan.other` 为 PETG 90%、PLA A1 / A1 mini 80% / P2S 100%。纹理 PEI 板默认床温为 PLA A1 系列 65°C / P2S 55°C，PETG A1 80°C / A1 mini 与 P2S 70°C；喷嘴为 PLA 220°C / PETG 255°C。显式传入的三区值优先。线宽、床温与冷却参考官方配置，但固定三区、慢速、4 秒最短圈时及 P2S 保守限流属于本程序编织策略，没有完整复制 Bambu Studio 的动态工艺。

目前支持全局参数、随截面缩放、沿高度的错位渐变；不提供执行脚本、自定义任意逐层函数或代码的接口。截面主轴只根据轮廓点协方差估计；圆形、勒洛三角形等近对称截面不能只凭这个方向可靠推断扭转角。

## 4. 工具清单

| 工具 | 功能 | 是否需要打开工作台 |
| --- | --- | --- |
| `get_profiles` | 字段、单位、层级、生效条件、机型材料和 12 组默认配置 | 否 |
| `inspect_stl` | 读取 STL、拓扑、修复报告、代表截面与可选逐层表 | 否 |
| `list_workbenches` | 列出本机工作台和可选择的 `session_id` | 是 |
| `get_workbench_state` | 当前模型、纹理、打印、视图、busy 和 revision | 是 |
| `load_model` | 明确单位导入 STL，可选择内存修复；异步分析 | 是 |
| `validate_parameters` | 工艺、纹理、完整实际路径、边界与连续性校验 | 否 |
| `apply_parameters` | 通过模型、revision 和全路径校验后原子填写 | 是 |
| `set_preview` | 相机角度/视图、缩放、平移、进度和显示模式 | 是 |
| `render_preview` | 渲染指定角度的新 PNG，默认附带 MCP 图片内容 | 否 |
| `export_gcode` | 校验后导出新 G-code，拒绝覆盖 | 否 |
| `export_3mf` | 导出保留原始路径的 .gcode.3mf；kind 可省略或为 sliced | 否 |
| `open_simulator` | 打开已有 G-code 或本程序／第三方单打印板切片 3MF 的内置仿真回放 | 是 |

`render_preview` 支持 `camera.view`（perspective/front/top）、`yaw_degrees`、`elevation_degrees`、`zoom`、像素平移 `pan_x`/`pan_y` 和 0～1 的 `progress`。默认输出 960×960，单边最多 2560，最多 4194304 像素；`include_image: false` 可只取路径与 JSON。PNG 必须写到现有目录中的新文件名。

本版共 12 个工具。`export_3mf` 与 `export_gcode` 使用相同模型、参数及打印配置字段，输出必须使用新的 `.gcode.3mf` 文件名。`kind` 可省略，默认且仅支持 `sliced`；`model` 已移除并明确报错。任务包完整保留普通导出的 G-code，支持内置回放，无需重新切片。接口拒绝覆盖已有文件，不发送打印机。

支持 A1 mini / A1 / P2S × 0.4 / 0.8 mm × Generic PLA / Generic PETG / Bambu PLA Translucent 的 18 组官方档案。其他机型／喷嘴／耗材不能借用身份导出。本机 Bambu Studio 02.09.01.70 验证了 A1 mini / 0.4 mm / GFA17 的预览和发送选择窗口，其他组合尚需相应设备验证。

**独立工具不会自动继承界面的参数。** 验证、生成 PNG、导出时，应把 `get_workbench_state` 返回的完整 `parameters`、`printing`、明确单位和修复选项传入，保证检视与导出使用同一配置；只传部分字段时其余使用引擎默认值。`apply_parameters` 才是合并到当前界面。

## 5. 可以直接给 Agent 的指令

> 连接 KoroWeave。先读取 get_profiles 与当前工作台；模型以工作台的 SHA 为准。检查实际 STL 的尺寸、每层周长和细腰风险，说明你如何选择波形、单元数量、每带圈数、起伏和错位。先保留我的实际机型、喷嘴、材料和温度配置。基础参数不足时再考虑进阶和精细项。将完整候选配置提交全路径校验；通过后用当前 revision 填写工作台，再输出正视和斜视的预览 PNG 自查。如果需要修订，重新读取状态。不要修改 STL，不要连接或发送打印机。最后等我确定工艺后，把同一配置导出到我指定的新 G-code 路径。

如果希望 Agent 自己选打印配置，需要明确告诉它实际机器、喷嘴、材料和其他工艺限制；不要让它凭模型猜测实机型号。AI 计算可作为参数建议，实机成型仍须按真实材料与设备试印核对。

## 6. 数据与写入规则

- 本地桥接只监听 `127.0.0.1`，动态端口加每次启动随机凭证，不监听局域网。会话记录保存在 `%LOCALAPPDATA%\Vase Studio\mcp\sessions`，关闭工作台时清理。
- 不修改原始 STL；可选修复仅用于当前内存分析。当前最多接收 256 MiB STL，最多分析 5000 个截面。
- 所有数值须为有限数；拒绝未知字段、整数隐式取整和无效单位。模型 SHA 不一致、界面 revision 已变化、源 STL 导入后被修改、工作台正忙都会拒绝写入。
- 填写时会重新校验完整生成路径，通过后在 Tk 主线程一次提交，并回读纹理/打印设置；提交异常会恢复原值。
- `export_gcode`、`export_3mf` 和 `render_preview` 不覆盖已有文件。不提供发送打印机、任意命令、脚本或代码执行工具。
- 预览和完整路径校验检查几何、工艺范围与连续性，不能代替实际材料下垂、粘附、散热或振动行为测试。

## 7. 接不上时

1. 检查配置里的 `KoroWeave MCP.exe` 路径是否存在；重新移动或解压后请复制新配置。
2. 确认客户端支持本地 **stdio MCP**，且参数是 `--mcp`。不要填网页 URL，也不要填根目录窗口启动程序。
3. 独立分析工具可直接用；实时填参前先启动工作台。多个工作台同时运行时用 `list_workbenches` 选定 `session_id`。
4. 出现 revision 变化，重新读取状态再计算；出现源文件改变，重新导入 STL。
5. `load_model` 返回 accepted 后，等待 busy 结束，不要在分析中覆盖导入。
