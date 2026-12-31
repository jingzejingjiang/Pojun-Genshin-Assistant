"""An on-demand combat input panel. No global keyboard hook or background microphone."""
from __future__ import annotations

import json
import os
import threading
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

PALETTES = {
    "mint": ("#202423", "#303634", "#f2f5f3", "#b3bfba", "#96dfc3"),
    "classic": ("#101524", "#20283c", "#f2efe8", "#a8b2c6", "#e2c68a"),
}


def send_order(channel, state, op, text="", online=False):
    if not state.get("active"):
        raise ValueError("尚未确认本场队伍，请回到战斗后再试")
    payload = dict(op=op, session=state["session"], revision=state["revision"])
    if op == "chat":
        payload.update(text=text.strip(), online=online)
    # Share the hub's revision lock with other local clients whenever it launched us.
    port = os.environ.get("POJUN_BATTLE_PORT")
    if not port:
        return channel.apply(payload)
    request = Request(f"http://127.0.0.1:{int(port)}/api/battle",
                      data=json.dumps(payload).encode(), headers={"Content-Type":"application/json"})
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            raise ValueError(json.load(exc).get("error", "未能应用指令")) from exc
    if not result.get("active") or result.get("session") != state["session"]:
        raise ValueError("本场已结束")
    return result


def transcribe(audio, model_path):
    from faster_whisper import WhisperModel
    model = WhisperModel(str(model_path), device="cpu", compute_type="int8", cpu_threads=3,
                         local_files_only=True)
    segments, _ = model.transcribe(audio, language="zh", beam_size=1, condition_on_previous_text=False,
                                   initial_prompt="简体中文。战斗指令，破盾，血量，大招，队伍。")
    text = "".join(s.text for s in segments if s.no_speech_prob < .6).strip()
    if not text:
        raise ValueError("没听清，请重试或直接输入")
    import re
    return re.sub(r"^([一二三四])号", lambda m: str("一二三四".index(m[1])+1)+"号", text)


def dictate(stop, discard, model_path):
    """Capture one short phrase, in memory only, stopping on cancel or after six seconds."""
    try:
        import numpy as np
        import sounddevice as sd
        from faster_whisper import WhisperModel  # noqa: F401
    except ImportError as exc:
        raise ValueError("未安装离线语音组件，请用文字输入") from exc
    if stop.is_set():
        raise ValueError("已取消录音")
    chunks = []
    try:
        with sd.InputStream(channels=1, samplerate=16000, dtype="float32") as stream:
            for _ in range(60):
                if stop.is_set():
                    break
                samples, _ = stream.read(1600)
                chunks.append(samples[:, 0].copy())
    except Exception as exc:
        raise ValueError("麦克风不可用，请检查输入设备或权限") from exc
    if discard.is_set() or len(chunks) < 3:
        raise ValueError("录音太短，请重试")
    audio = np.concatenate(chunks)
    if np.max(np.abs(audio)) < .01:
        raise ValueError("没有听到声音，请重试")
    try:
        return transcribe(audio, model_path)
    except (ImportError, OSError, RuntimeError) as exc:
        raise ValueError("本机离线语音模型不可用，请用文字输入") from exc


def status_line(state):
    if not state.get("active"):
        return "等待确认战斗和四人队伍"
    items = [state.get("order") or "按原手法执行"]
    if state.get("pending"):
        items.append("已提交，返回战斗后核对")
    elif state.get("blocking"):
        items.append("正在留大")
    if state.get("shield") == "broken":
        items.append("已破盾")
    elif state.get("shield_percent") is not None:
        items.append(f"敌盾 {state['shield_percent']}%")
    return "  ·  ".join(items)


class BattleChat:
    def __init__(self, channel):
        self.channel = channel
        self.opened = threading.Event()
        self._thread = None

    def open(self, x, y, parent=None):
        if self.opened.is_set() or (self._thread and self._thread.is_alive()):
            return
        self.opened.set()
        if parent is not None:
            self._show(x, y, parent)
        else:
            self._thread = threading.Thread(target=self._show, args=(x,y,None), daemon=True, name="battle-chat")
            self._thread.start()

    def _show(self, x, y, parent):
        import tkinter as tk
        from .overlay_settings import read_theme, settings_path
        BG, PANEL, FG, MUTED, ACCENT = PALETTES[read_theme(settings_path(self.channel.config))]
        try:
            win = tk.Toplevel(parent) if parent is not None else tk.Tk()
            win.withdraw()
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg=BG, highlightbackground=ACCENT, highlightthickness=1)
            from .voice_pack import VoicePack
            model_path = VoicePack(self.channel.config).model()
            state = self.channel.status()
            stop, discard = threading.Event(), threading.Event()
            busy = None
            font = ("Microsoft YaHei UI", 10)
            body = tk.Frame(win, bg=BG, padx=15, pady=12)
            body.pack(fill="both", expand=True)
            head = tk.Frame(body, bg=BG)
            head.pack(fill="x")
            tk.Label(head, text="本场指令", font=(*font, "bold"), fg=FG, bg=BG).pack(side="left")
            note = tk.Label(body, text=status_line(state), font=(font[0],9), fg=MUTED, bg=BG, anchor="w", wraplength=390, justify="left")
            note.pack(fill="x", pady=(3,10))
            row = tk.Frame(body, bg=PANEL)
            row.pack(fill="x")
            field = tk.Entry(row, font=font, width=27, bg=PANEL, fg=FG, insertbackground=FG,
                             relief="flat", highlightthickness=0, selectbackground="#426556")
            field.pack(side="left", padx=10, pady=9, expand=True, fill="x")
            foot = tk.Frame(body, bg=BG)
            foot.pack(fill="x", pady=(9,0))
            online = tk.BooleanVar(master=win, value=False)
            tk.Checkbutton(foot, text="需要时向模型发送文字和队名", variable=online, bg=BG, fg=MUTED,
                           selectcolor=PANEL, activebackground=BG, activeforeground=FG,
                           font=(font[0],9), highlightthickness=0, bd=0).pack(side="left")

            def button(host, text, action, primary=False):
                b = tk.Button(host, text=text, font=font, padx=9, pady=3, relief="flat", cursor="hand2",
                              bd=0, highlightthickness=0, command=action, bg=ACCENT if primary else host["bg"],
                              fg=BG if primary else FG, activebackground=ACCENT, activeforeground=BG,
                              disabledforeground="#818e88")
                b.pack(side="right")
                return b

            def close():
                discard.set()
                stop.set()
                win.withdraw()
                if not busy:
                    win.destroy()

            def finish(op, result, error):
                nonlocal state, busy
                busy = None
                if discard.is_set():
                    win.destroy()
                    return
                field.config(state="normal")
                mic.config(text="语音", state="normal")
                send.config(state="normal")
                if error:
                    note.config(text=error, fg="#f3c48c")
                    latest = self.channel.status()
                    if latest.get("session") == state.get("session"):
                        state = latest
                elif op == "voice":
                    field.delete(0,"end")
                    field.insert(0, result)
                    note.config(text="请核对转写，按回车发送", fg=MUTED)
                else:
                    state = result
                    field.delete(0,"end")
                    note.config(text=status_line(state), fg=ACCENT)
                undo.config(state="normal" if state.get("can_undo") else "disabled")
                field.focus_set()

            def start(op):
                nonlocal busy
                if busy:
                    if busy == op == "voice":
                        stop.set()
                        mic.config(state="disabled")
                        note.config(text="正在本机转写…")
                    return
                text, ai = field.get().strip(), online.get()
                if op == "chat" and not text:
                    note.config(text="试试「破盾后再开大」或「2号留大」", fg=MUTED)
                    return
                if not state.get("active"):
                    note.config(text="请回到战斗，确认队伍后再打开对话")
                    return
                busy = op
                stop.clear()
                for widget in (field, send, undo):
                    widget.config(state="disabled")
                if op == "voice":
                    note.config(text="正在听，点击停止或等待 6 秒", fg=ACCENT)
                    mic.config(text="停止")
                else:
                    mic.config(state="disabled")
                    note.config(text="正在核对本场指令…", fg=MUTED)

                def run():
                    result, error = None, ""
                    try:
                        if op == "voice":
                            result = dictate(stop, discard, model_path)
                        else:
                            result = send_order(self.channel, state, op, text, ai)
                    except ValueError as exc:
                        error = str(exc)
                    except Exception:
                        error = "连接中断，请重新打开对话核对战况"
                    win.after(0, finish, op, result, error)
                threading.Thread(target=run, daemon=True, name="battle-chat-input").start()

            button(head, "×", close)
            undo = button(head, "撤销", lambda: start("undo"))
            if not state.get("can_undo"):
                undo.config(state="disabled")
            send = button(row, "发送", lambda: start("chat"), True)
            mic = button(row, "语音", lambda: start("voice"))
            if model_path is None:
                mic.pack_forget()
            tk.Label(foot, text="仅本场有效", bg=BG, fg=MUTED, font=(font[0],9)).pack(side="right")
            win.bind("<Escape>", lambda _: close())
            field.bind("<Return>", lambda _: start("chat"))
            win.protocol("WM_DELETE_WINDOW", close)
            win.update_idletasks()
            w, h = win.winfo_reqwidth(), win.winfo_reqheight()
            x = max(0, min(x, win.winfo_screenwidth()-w))
            y = max(0, min(y, win.winfo_screenheight()-h))
            win.geometry(f"+{x}+{y}")
            win.deiconify()
            win.lift()
            field.focus_force()
            if parent is None:
                win.mainloop()
            else:
                parent.wait_window(win)
        finally:
            self.opened.clear()
