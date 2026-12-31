# 破军开发导航 v0.6.0

最后更新 2026-12-31

- 控制中心通过 scripts/run_launcher.py 调用 pojun/hub_api.py。桌面宿主在 scripts/launcher_stub.cs。
- [本场指令](docs/battle-orders.md)由 pojun/battle_chat.py 和本机接口共用，battle_orders.py 核对战斗会话和版本。语音模型由 pojun/voice_pack.py 按需准备，配色由 pojun/overlay_settings.py 保存。
- 浮窗入口为 scripts/run_overlay_v2.py。画面处理和战斗调度位于 pojun/games/genshin_theater/ 下的 runtime_engine.py、live_session.py、combat_director.py、combat_coach.py。
- online_choice.py 校验在线推荐，shield_plan.py 处理黄盾动作，auto_battle.py 在站位和前台状态允许时执行。
- overlay_inventory.py 负责安全场景与用户中断，hub_inventory.py 核对账号，importers/ocr_inventory.py 校验输出。
- 真实账号、配置、游戏素材和诊断日志不进入源码。回归使用合成测试，额外回放依赖本地输入。
