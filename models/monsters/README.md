# 本地怪物图鉴

`index.json` 以 PNG 文件名去掉扩展名为键。图标对应多个名称或匹配不够明确时返回空字符串。`mechanics.json` 按相同键存放已核对的基础机制，`source` 和 `additional_sources` 指向资料来源。剧诗变体、关卡效果和即时状态需另读界面。

`read_monsters(frame, "events")` 保留各卡槽位。`read_monsters(frame, "boss_preview")` 从左到右读取底部可见的圆形首领图标，结果下标不代表幕次。机关·算力增幅器的图标不能单独证明是历经百战变体。

图标请在本机用 scripts/install_icons.py 从已授权的 PNG 目录安装。
