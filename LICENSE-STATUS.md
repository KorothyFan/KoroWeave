# 许可状态

项目维护者已确认初始代码和课程模型均获得公开分发同意，并选择项目代码采用 **AGPL-3.0**。标准许可全文见根目录 `LICENSE`。

初始程序包含其他作者的代码，课程 STL 来自初始程序包。保留文件中已有的作者、来源和第三方许可说明。对模型和衍生示例已确认公开分享权限；这不表示第三方组件被重新许可。

第三方组件继续适用各自的原许可证。Bambu Studio 配置的 AGPL-3.0 文本、来源与文件哈希保存在 `source/vase_studio/machine_presets/`，其他许可见 `LICENSES/` 与 [第三方说明](THIRD_PARTY_NOTICES.md)。

源码仓库与 Windows 便携包 **均不随包分发 FFmpeg 二进制**。内置动画默认提供 GIF 导出（由 Pillow 完成）；如需导出 MP4，可由用户自行提供本机 FFmpeg（放于程序目录、加入系统 `PATH` 或设置 `VASE_FFMPEG_EXE`），源码运行时也可通过可选 `imageio-ffmpeg` 提供。因此源码仓库与 Windows Release 附件均无待补的二进制对应源码阻塞项。
