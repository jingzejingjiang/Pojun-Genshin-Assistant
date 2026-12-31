# 破军本场指令与外部 Agent 接入 v1

在游戏的战斗浮窗点「对话」，输入期间自动操作暂停。关闭对话框后返回战斗。浮窗核实战斗和四人队伍后可输入「破盾后再开大」「2号留大」「敌人血量到30%再开大」。也可用队员名替代序号。常用说法在本机解析，勾选「需要时向模型发送文字和队名」后才会将无法解析的指令和队员名交给现有网关。请勿在指令中输入账号或密钥。

一次保留一条限制，新指令替换上一条。撤销回到上一个版本，恢复原手法清除限制。最多保留最近 32 次修改。换队、换幕、结束战斗后失效。大世界仅在遇敌且已有可执行手法时开放，连续脱离超过 3.35 秒后重建会话。已发出的按键无法收回。

限制只作用于原手法中的 Q。破盾要求同一首领的盾条连续确认有盾再确认消失。重新起盾或读数不明会保留 Q。普通怪只覆盖当前能稳定识别的单目标火盾。此前已确认有盾，同一轨迹连续三次看到盾条区域恢复为背景且血量下降超过 2 个百分点，才放行。多目标、遮挡、轨迹变更和缺证据时继续保留。血量条件要求单一目标连续可比，读不到时继续留大。条件满足后仍检查充能、冷却、前置动作和自动战斗开关。手法本来没有 Q 时不会补一个 Q。

## 本机 HTTP

使用启动器已有地址，默认仅监听 127.0.0.1。脚本启动时读取 `scripts/run_launcher.py` 输出的 `HUB_URL`，也可通过 `--port-file` 指定本地端口文件。只向可信本机进程提供地址。接口没有独立身份认证，禁止转发到公网。

1. GET `/api/battle`。只有 `active=true` 才允许修改。读取本场 `session` 和最新 `revision`。战况超过 2 秒未刷新时视为不可用。
2. POST 同一路径，使用 `application/json`。每次都带刚读到的会话和版本。重复提交旧版本会被拒绝。禁止绕过当前版本覆盖玩家改动。
3. 返回 `pending=true` 代表等待浮窗接收。下一次查看战况时，`applied` 等于提交后的 `revision` 才表示浮窗已接收。`blocking` 表示当前限制，不能当作按键或技能命中证明。

```python
import json
from urllib.request import Request, urlopen

def hold_until_shield_break(hub_url):
    url = hub_url.rstrip("/") + "/api/battle"
    with urlopen(url, timeout=2) as r:
        state = json.load(r)
    if not state["active"]:
        return state
    body = dict(op="set", session=state["session"], revision=state["revision"],
                rule=dict(mode="after_shield", slot=0))
    request = Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=2) as r:
        return json.load(r)
```

| op | 额外字段 |
| --- | --- |
| set | rule 含 mode 和 slot。hold 留大，after_shield 等破盾，hp 另带整数 percent 1–99。slot 取 0 表示全队，1–4 表示单人 |
| chat | text 最多 100 字。online 默认 false，外部程序优先直接使用 set |
| undo | 无 |
| clear | 无 |

战况包含队伍 party、当前 slot、幕次 act、已知 enemies、当前技能和大招就绪信号 skill_ready 与 burst_ready、目标血量 target_hp、首领盾况 shield、普通元素条 element_bar 和特殊目标 target。未知值保持空。接口不接受脚本、鼠标坐标、直接按键或启动战斗。

## 技能反馈与手法恢复

本场指令面板在浮窗核实战斗后出现。GET /api/battle 的 last_cast 为最近一次技能反馈，日志 combat_cast_result 保存状态变化、轮次、步骤、尝试次数和耗时。pressed 表示已按，retry 表示允许一次有依据的补按，pending_effect 表示按计划接普攻后再核对，confirmed 表示已观察到释放证据，unconfirmed 表示缺少证据。hit 为空时无法判断命中。敌人掉血可能来自其他来源，不能证明某次技能打中。

冷却数字、技能图标变化、飞行状态等证据分别核对。已按未确认的技能短暂避开重复尝试，跳过缺少必要前置条件的攻击，保留能独立执行的技能。combat_decision 中的“重排剩余手法”记录原因、下一步和是否被拦截。只在原手法中找合法动作，不自动生成额外按键。

## 特殊目标校准

没有模板时，在当前敌人的机制提示出现后，比较提示前后的画面，补偿镜头移动，过滤闪光和遮挡。连续三次观察到位置、大小、颜色相近的新物体时，返回 suspected 和最多四个 candidates，浮窗显示疑似方向。快速运动、画面剧变或没有提示前的参照帧时可能漏报。低置信度结果不触发切人。

由 `models/monsters/mechanics.json` 的 target_event 绑定已辨明的单一敌人。提示文字记录为 prompt。精确匹配需将游戏画面等比缩到 540 像素高，裁取紧贴目标且纹理清晰的灰度或彩色 PNG 放到 `models/monsters/targets/<label>.png`。建议边长 12–240 像素，避免文字、准星和光效。当前使用的标签有月锚岩、火榴果。没有随本次改动附带实机模板。

定位在游戏画面中部匹配三个尺度。缺模板为 no_template，候选相近为 ambiguous。连续两帧位置一致后才返回 located 和相对游戏画面左上角的 x、y 比例，超时丢弃。目标有对应元素时，仅允许提前访问原手法中已就绪且满足前置条件的动作，仍需玩家瞄准。新模板应在含目标、无目标、多目标及遮挡画面上分别回放核对。
