# 咏伴 0.13.0 · 图形兼容保护、旧版网易云适配与双注音同显

- **图形渲染兼容与闪退保护**：在「设置 → 阅读与播放 → 图形渲染」提供自动、标准硬件加速、兼容渲染（关闭 GPU 光栅化）和软件渲染四档，并支持 `--render-mode=compat` 等启动参数。若运行连续异常，自动模式会在下次启动尝试兼容渲染并提示恢复；渲染进程意外退出时自动重载并恢复当前进度与循环状态。同时加入 Windows 进程生命周期回收（不影响正在播放的网易云和更新助手）、便携目录写入权限预检与规范 EXE 版本信息，避免崩溃残留进程或无权限目录静默失败。
- **旧版网易云 2.x 适配与连接优化**：新增旧版网易云桌面播放条（如 2.10.13）直连适配，保留 3.x 直连与 Windows 媒体会话回退。已知歌曲 ID 时优先加载歌词、后台补充候选版本；播放与跳转指令加入切歌、切源与连续微调合并保护，云端 A/B 循环连续失败时自动取消并提示。在「设置 → 连接与更新」新增脱敏诊断报告导出与日志目录入口。
- **假名与罗马音同时显示**：顶栏同时打开「注音」与「罗马音」时，原文上方保留假名、下方紧凑对照罗马音、最下方显示中文译文；单独勾选「罗马音」也可直接显示罗马音。
- **更多练唱顺手改进**：快进 / 后退微调步长支持自选预设或自定义（默认仍为 0.1 秒，按住 Shift 为十分之一）；按住 Alt 点击歌词词语或注音可直达逐词编辑器定位到对应词；日语候选读音旁附带罗马音参考；修复中文原句改写为日文后不生成罗马音的问题；记住上次成功导出歌词的目录；减少高刷新率下的无意义进度条与高亮重绘。

## Windows x64 下载

| 文件 | GitHub 直连 | 国内加速 |
| --- | --- | --- |
| 0.12.0 → 0.13.0 增量补丁 | [下载补丁](https://github.com/AsaMisogi/Utatomo-NCM-Lyrics/releases/download/v0.13.0/Utatomo-0.12.0-to-0.13.0-patch.zip) | [下载补丁](https://gh-proxy.org/https://github.com/AsaMisogi/Utatomo-NCM-Lyrics/releases/download/v0.13.0/Utatomo-0.12.0-to-0.13.0-patch.zip) |
| 0.13.0 完整便携包 | [下载便携包](https://github.com/AsaMisogi/Utatomo-NCM-Lyrics/releases/download/v0.13.0/Utatomo-0.13.0-windows-x64.zip) | [下载便携包](https://gh-proxy.org/https://github.com/AsaMisogi/Utatomo-NCM-Lyrics/releases/download/v0.13.0/Utatomo-0.13.0-windows-x64.zip) |

**已装 0.12.0**：在「设置 → 连接与更新」下载增量补丁，点「重启并更新」。手动更新请把补丁解压到单独的空目录，退出旧版，再运行补丁里的 `Utatomo-Update.exe`，选中旧版程序。

**首次使用或更早版本**：将完整便携包解压到可写的空目录（例如 `D:\Utatomo`，不要放在受权限限制的 `Program Files` 目录）。迁移时请先退出旧版，复制原来的 `data` 文件夹到新版目录，再启动 `Utatomo.exe`。

离线日语字典摘编自 [KANJIDIC2 与 JMdict](https://www.edrdg.org/edrdg/licence.html)（© James William Breen 与 EDRDG），摘编数据同样采用 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)。[字典说明和数据来源](https://github.com/AsaMisogi/Utatomo-NCM-Lyrics/blob/v0.13.0/docs/日语字典.md)
