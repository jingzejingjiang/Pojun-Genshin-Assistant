# 剧诗角色技能索引

数据来自 [theBowja/genshin-db](https://github.com/theBowja/genshin-db) 的 [npm 5.2.18 包](https://www.npmjs.com/package/genshin-db/v/5.2.18)。社区整理的技能资料可能与当前客户端有差异。游戏内容权利归原权利人。

`catalog.json` 记录 124 名角色和旅行者的 7 种元素形态。E 表示元素战技，Q 表示元素爆发。冷却、持续时间和能量消耗来自中文标签与同一版本的数值表。数值区间表示不同天赋等级的变化。名称相近的计时分别保留，例如弹片留存与炮击时长。词条表示原文提到了相应机制，具体触发条件仍需结合技能说明。索引未纳入命座、武器、圣遗物和实时冷却修正。

`reviewed.json` 保存 12 名角色的机制摘要，供生成时合并。更新数据版本后要重新核对这些摘要。其余角色按技能名称、时间、资源和关键词自动摘要。保留此文件以便重新生成完整索引。

在项目根目录运行以下命令。默认获取指定版本的公开数据包，检查其完整性后生成索引。运行时只读取本地文件。

```powershell
python scripts/sync_theater_skills.py
python scripts/sync_theater_skills.py --check
python scripts/sync_theater_skills.py --archive path/to/genshin-db-5.2.18.tgz
```

`compact_skills(names)` 返回按输入名称索引的中文摘要，每人最多 120 字。可用中文名或英文数据键。请为旅行者指明元素，例如岩主或 TravelerGeo。缺失条目会省略。
