# 参与开发

项目代码采用 AGPL-3.0，完整条款见 `LICENSE`；初始代码与模型公开分发同意已由项目维护者确认。发布整理状态见 `LICENSE-STATUS.md`。

建议使用 Windows 64 位与带 Tkinter 的 Python。当前应用及便携包检查基于 Python 3.9.12；CI 配置使用 Python 3.11，首次在 GitHub 执行的结果尚未获得。

```powershell
python -m pip install -r source/requirements.txt
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/check_agent_api.py
```

没有硬件 OpenGL 的环境会跳过相应 GPU 测试。真实沙漏模型回归是可选项，可通过 `VASE_TEST_HOURGLASS_STL` 环境变量提供自己有权使用的 fixture；仓库不携带私人测试模型。

Windows 桌面完整检查：

```powershell
python source/run.py --release-check test-results/source
```

此命令会创建真实 Tk 窗口并验证文件拖入、导出、回放和动画，不能作为 Linux 无界面的完整桌面验证。它不会连接打印机。

改动几何或挤出逻辑时，请同时核对预览、G-code 和切片任务 3MF 使用的路径及单位；不要用跳过检查来处理自交、越界或温度错误。软件检查通过不等于实物成型通过。

新增参数控制界面检查：

```powershell
python tests/check_parameter_feedback_ui.py
python tests/check_quick_texture.py
python tests/check_openness_ui.py
```

这些脚本创建真实窗口，需交互式Windows桌面；不会连接打印机。

镂空计算界面检查使用真实OpenGL后端，需要交互桌面和OpenGL 3.3；覆盖联合扫描、无自动应用、镂空条按已测分数联动、旧建议失效和取消。它与单元测试均不验证实物成型。

动画画幅与独立上移的真实窗口检查（需交互桌面）：

```powershell
python tests/check_animation_canvas_ui.py
```

比例、像素限制、竖版实际GIF/MP4与组合镜头在`test_animation_sizes.py`中验证，MP4 解码检查仅在本机检测到 FFmpeg（如通过可选 `imageio-ffmpeg` 或系统 `PATH`）时执行，否则自动跳过。窗口测试不连接打印机。
