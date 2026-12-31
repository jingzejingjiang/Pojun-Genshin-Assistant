"""Click-through combat queue. Never invokes OCR, a model, or input."""
from functools import lru_cache

from PIL import Image, ImageDraw

_GOLD = "#f2d493"
_MUTED = "#a9b7cc"
_PAPER = "#f5f2eb"
_GREEN = "#7be4b0"


def render_rotation_panel(rows, *, mint=False):
    if not rows:
        return None
    state = rows[0].get("mode", "手动")
    items = tuple((r["slot"], r["name"], r["action"], round(r.get("seconds",0),1),
                   r.get("note",""), r["cycle"], r["step"]) for r in rows[:6])
    return _panel(state, items, mint)


@lru_cache(maxsize=12)
def _panel(state, items, mint=False):
    from .overlay_layered import _load_font, _fit_line
    image = Image.new("RGBA", (356, 308))
    d = ImageDraw.Draw(image)
    accent = "#96dfc3" if mint else _GOLD
    d.rounded_rectangle((1,1,354,306),16,fill=(28,32,31,244) if mint else (13,17,31,237),
                        outline=accent if mint else "#daba76",width=2)
    if not mint:
        d.rounded_rectangle((6,6,349,301),12,outline="#635233",width=1)
    def text(x,y,s,size,color,bold=False,anchor="lm",width=None):
        font = _load_font(size,bold)
        if width and d.textlength(s,font=font)>width:
            s = _fit_line(d,s,font,width-14)[0]+"…"
        d.text((x,y),s,font=font,fill=color,anchor=anchor)
    auto = state=="自动中"
    cycle = items[0][5]
    text(18,26,"出招顺序",17,accent,True)
    text(101,27,f"第 {cycle} 轮",13,_MUTED)
    text(336,26,state,14,_GREEN if auto else accent,True,"rm",160)
    d.line((18,46,338,46),fill="#44544d" if mint else "#60563e")
    for i,(slot,name,action,seconds,note,turn,step) in enumerate(items):
        y=70+i*36
        highlight = i==0
        ink = "#171926" if highlight else _PAPER
        if highlight:
            d.rounded_rectangle((12,y-17,344,y+16),7,fill=accent)
            d.polygon(((23,y-5),(23,y+5),(31,y)),fill=ink)
        else:
            text(27,y,str(i),12,_MUTED,anchor="mm")
        text(42,y,name,15,ink,highlight,width=100)
        button = {"切人":str(slot),"普攻":"左键","重击":"长按左键","长按E":"长按 E"}.get(action,action)
        d.rounded_rectangle((145,y-12,220,y+12),5,fill="#303b36" if mint else "#242b40" if highlight else "#303952")
        text(182,y,button,14,_PAPER,True,"mm")
        if highlight and state not in ("自动中","手动接管","手动"):
            detail = "暂缓按键"
        elif seconds:
            detail = {"进行中":"剩 ", "上限":"最多 "}.get(note,"")+f"{seconds:g} 秒"
        elif action=="切人":
            detail = "切换角色" if turn==cycle else "下轮切换"
        else:
            detail = note or {"E":"元素战技","Q":"元素爆发"}.get(action,"")
        text(334,y,detail,13,ink if highlight else accent if "冷却" in detail else _MUTED,
             False,"rm",107)
    d.line((18,271,338,271),fill="#44544d" if mint else "#60563e")
    text(18,286,"Shift / 右键  闪避",13,_MUTED)
    text(337,286,"F8  开关自动战斗",13,accent,False,"rm")
    return image
