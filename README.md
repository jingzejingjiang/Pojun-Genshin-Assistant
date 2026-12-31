# 破军 · 原神配队与自动战斗助手

**Pojun Genshin Assistant** · Windows x64 · v0.6.0

在幻想真境剧诗的选卡页查看候选、在配队页查看四人分工和起手顺序、在战斗中查看下一步动作。支持手动跟打，也能用 F8 开关前台自动战斗。日常模式在识别到敌人后才允许出招。

## 局内对话与外观

- 在「浮窗设置 → 外观」切换经典蓝金或炭灰薄荷。配色保存在本机。
- 战斗浮窗点「对话」，输入「破盾后再开大」或「2号留大」，按回车发送。输入时暂停自动操作，关闭后回到战斗。指令可撤销，只约束本场已有手法中的大招。详见[本场指令与本地接口](docs/battle-orders.md)。
- 默认使用文字。「浮窗设置 → 局内对话」可以启用本机已有的 Whisper Small，也可选择下载约 486 MB 的模型。点击「语音」后本地转写，核对文字再发送。勾选在线理解时，无法在本地解析的指令和队名会交给已配置的模型。

## 获取 Windows 版

带版本标签的构建可从 [GitHub Releases](https://github.com/jingzejingjiang/Pojun-Genshin-Assistant/releases) 下载。主分支更新可从 Actions 获取。

打开 [单文件构建](https://github.com/jingzejingjiang/Pojun-Genshin-Assistant/actions/workflows/release-portable.yml)，选择绿色的运行记录，在 Artifacts 中下载 **Pojun-Genshin-Assistant-Windows-x64**。GitHub 下载的压缩包内只有一个程序。下载 Actions 产物需要登录 GitHub。

1. 把 `Pojun-Genshin-Assistant.exe` 放在可写的本地文件夹。第一次启动会在旁边释放独立运行目录，后续双击同一个 EXE 即可。请保留这个目录，账号资料和设置位于其中的 `data/`。
2. 使用 Windows 10/11 x64 和 Microsoft Edge WebView2 Runtime。启动控制中心，在“大脑与网关”设置自己的在线模型、地址和密钥。在线请求可能按服务商规则计费。
3. 使用中文游戏界面，优先选择 16:9。开启浮窗，先核对识别到的角色与敌人。按 F7 应用选人，按 F8 开关自动战斗，按 Esc 暂停。窗口失焦、场景不明或输入受限时暂停操作。
4. 可在“账号与角色”导入自己的 GOOD 文件。公开展示柜只能提供已展示的角色，无法还原完整背包。角色、武器和圣遗物扫描需要另装下方列出的本地组件。

## 功能与边界

| 场景 | 助手提供的内容 | 需要留意 |
| --- | --- | --- |
| 选卡与招募 | 识别选项、花费和可用角色，结合本局记录在线规划 | 识别不足时可手动复核，发图按钮会调用配置的在线视觉服务 |
| 配队 | 结合时间、敌人、场地、角色活力和已导入练度选择队伍 | 敌人图标和角色识别依赖本机素材，缺失信息会影响判断 |
| 手法 | 在线生成普通输出和破盾动作，按实际站位校验 | 网络延迟和技能动画会影响执行，按键回执不能证明命中 |
| 战斗 | 观测目标进度、冷却、血量和部分首领黄盾，提示人工接管 | 需要玩家控制移动和视角。无法识别所有盾型，也不保证通关 |
| 账号 | UID 核对、GOOD 导入导出、可选展示柜同步和 OCR 读取 | 背包核对请回到安全大世界，关闭 F8，扫描期间右键或 F12 中止 |

## 选装数据和工具

程序包含本地文字 OCR、浮窗、控制中心、技能和怪物机制索引及输入执行模块。个人游戏截图、角色及怪物原图、额外的角色分类模型和账号数据均未打包。缺少图标时，依赖头像匹配的敌人识别及选人功能会受限。

在首次运行后生成的 Pojun 目录打开 PowerShell。将下面的路径换成有权使用的 PNG 原图目录，文件名需与模型目录中的索引一致。去掉 `--check` 执行安装，已有同名图标保留。重启浮窗生效。

```powershell
.\python-embed\python.exe scripts\install_icons.py "D:\游戏图标" --check
```

- [GGScannerOCR](https://github.com/Anyrainel/GGScanner/releases/tag/v2026.12.29) 用于完整库存读取。将匹配版本的 GGScannerOCR.exe、onnxruntime.dll 和 data/good_config.json 放在 `tools/ggscanner/`，扫描器启动时会核验文件。请先确认导出条目，部分或异常结果不会作为完整库存入库。
- [Irminsul](https://github.com/konkers/irminsul) 是可选的外部导出工具。
- [gcsim](docs/gcsim-live.md) 用于可选模拟。用 `python scripts/install_gcsim.py --help` 查看安装参数。模拟估算无法替代游戏实测。
- 角色机制、赛季和怪物数据可分别通过 scripts 下的 sync_theater_skills.py、sync_theater_season.py、sync_monster_mechanics.py 更新。脚本访问各自的公开上游，先阅读帮助和来源说明。
- [开发导航](AGENT_MAP.md) · [第三方说明](THIRD_PARTY_NOTICES.md) · [项目许可](LICENSE)

## 从源码运行

安装 Python 3.12 x64，在项目根目录使用 PowerShell。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/run_launcher.py --open-browser
```

执行 `python -m pytest -q` 进行本地测试。单文件构建需安装 .NET Framework 4.8，并使用包含 Tcl/Tk 的 Python 3.12。执行 `python scripts/build_single_exe.py`，程序会下载并核验 WebView2 SDK，安装依赖，编译启动器并验证解压后的运行环境。产物在 `dist/`。

## 隐私与使用说明

默认通过本地画面读取信息。在线规划会向你配置的服务发送相应游戏信息。选择截图复核会发送画面，启用展示柜同步会将 UID 发送给展示柜服务。请勿分享本机的配置文件、数据库、扫描目录或含 UID 的调试日志。

本项目为独立的第三方工具，与游戏官方无隶属关系。自动操作会产生真实前台输入。使用前请自行确认游戏规则，遇到异常立即停止。

## 相关项目和资料

- [BetterGenshinImpact](https://github.com/babalae/better-genshin-impact) · [genshin-db](https://github.com/theBowja/genshin-db) · [Supervision ByteTrack](https://github.com/roboflow/supervision)
- [EnkaNetwork/API-docs](https://github.com/EnkaNetwork/API-docs) · [frzyc/genshin-optimizer](https://github.com/frzyc/genshin-optimizer) · [LeiShi1313/genshin-good-exporter](https://github.com/LeiShi1313/genshin-good-exporter)
- [BWIKI 原神](https://wiki.biligame.com/ys/) · [KeqingMains](https://keqingmains.com/) · [bettergi-scripts-list](https://github.com/babalae/bettergi-scripts-list)
