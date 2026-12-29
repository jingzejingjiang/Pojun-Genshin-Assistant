"""Pojun Dark Control Hub for Genshin Pojun (v0.6.0).

Pure Python tkinter/ttk dark dashboard (zero Electron/Qt bloat) that sits in front
of the V2 minimalist translucent dual-window overlay:
- Left sidebar navigation: 首页 · 启动 / 账号与角色 / 大脑与网关 / 赛季数据 / 自检与日志
- Managed subprocess lifecycle for `scripts/run_overlay_v2.py` (clean start/stop + live logs)
- Zero-config GUI forms for DEEPSEEK_API_KEY, GOOD.json import,
  and dynamic SeasonDatabase inspection (no hardcoded monthly Bosses or characters).
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from . import __version__
from .games.genshin_theater.account_store import (
    DEFAULT_CONFIG_PATH,
    REPO_ROOT,
    AccountStore,
    load_local_config,
    save_local_api_key,
)
from .games.genshin_theater.deepseek_analyst import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
)
from .games.genshin_theater.season_db import SeasonDatabase

# Pojun obsidian-navy + champagne-gold palette
C_BG = "#121622"
C_SIDEBAR = "#0D1019"
C_CARD = "#1A2030"
C_CARD_BORDER = "#2A3348"
C_TEXT = "#F4EFE6"
C_MUTED = "#9AA4B2"
C_GOLD = "#C8A96A"
C_GOLD_BRIGHT = "#F2C96B"
C_CYAN = "#45D4FF"
C_GREEN = "#4ADE80"
C_RED = "#F87171"
C_BTN = "#242D42"
C_BTN_HOVER = "#2F3B56"

FONT_TITLE = ("Microsoft YaHei UI", 15, "bold")
FONT_H2 = ("Microsoft YaHei UI", 11, "bold")
FONT_BODY = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_MONO = ("Consolas", 9)


def _python_exe() -> str:
    return sys.executable or "python"


class TheaterLauncherHub:
    """Pojun desktop control center launching the V2 overlay."""

    def __init__(self, *, config_path: str | Path = DEFAULT_CONFIG_PATH) -> None:
        self.config_path = Path(config_path)
        self.store = AccountStore()
        self.season_db = SeasonDatabase()
        self._overlay_proc: subprocess.Popen[str] | None = None
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._active_nav = "home"
        self._nav_buttons: dict[str, tk.Button] = {}
        self._pages: dict[str, tk.Frame] = {}

        self.root = tk.Tk()
        self.root.title(f"破军 · Pojun v{__version__}")
        self.root.geometry("920x600")
        self.root.minsize(820, 540)
        self.root.configure(bg=C_BG)
        if sys.platform == "win32":
            _ico_path = REPO_ROOT / "assets" / "app.ico"
            if _ico_path.is_file():
                try:
                    self.root.iconbitmap(str(_ico_path))
                except Exception:
                    pass
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_layout()
        self._refresh_all()
        self._switch_page("home")
        self.root.after(120, self._drain_logs)

    # ------------------------------------------------------------------ layout
    def _build_layout(self) -> None:
        # Left navigation sidebar
        sidebar = tk.Frame(self.root, bg=C_SIDEBAR, width=196)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        brand = tk.Frame(sidebar, bg=C_SIDEBAR, padx=16, pady=18)
        brand.pack(fill="x")
        tk.Label(
            brand, text="破军", bg=C_SIDEBAR, fg=C_GOLD_BRIGHT, font=FONT_TITLE, anchor="w"
        ).pack(fill="x")
        tk.Label(
            brand, text=f"Pojun · v{__version__}", bg=C_SIDEBAR, fg=C_MUTED, font=FONT_SMALL, anchor="w"
        ).pack(fill="x", pady=(2, 0))

        nav_items = [
            ("home", "▶  首页 · 启动"),
            ("accounts", "👤  账号与角色"),
            ("gateway", "🧠  大脑与网关"),
            ("season", "📜  赛季数据"),
            ("logs", "🖥  自检与日志"),
        ]
        for key, label in nav_items:
            btn = tk.Button(
                sidebar,
                text=label,
                anchor="w",
                padx=18,
                pady=11,
                bd=0,
                relief="flat",
                cursor="hand2",
                font=FONT_BODY,
                bg=C_SIDEBAR,
                fg=C_TEXT,
                activebackground=C_CARD,
                activeforeground=C_GOLD_BRIGHT,
                command=lambda k=key: self._switch_page(k),
            )
            btn.pack(fill="x", padx=8, pady=2)
            self._nav_buttons[key] = btn

        # Footer hint in sidebar
        footer = tk.Frame(sidebar, bg=C_SIDEBAR, padx=16, pady=14)
        footer.pack(side="bottom", fill="x")
        tk.Label(
            footer,
            text="只读截屏 · 零注入\nAlt 展开 · F9 识别 · F10/F11 调幕",
            bg=C_SIDEBAR,
            fg=C_MUTED,
            font=FONT_SMALL,
            justify="left",
        ).pack(anchor="w")

        # Right content container
        self.content = tk.Frame(self.root, bg=C_BG, padx=22, pady=18)
        self.content.pack(side="right", fill="both", expand=True)

        self._build_home_page()
        self._build_accounts_page()
        self._build_gateway_page()
        self._build_season_page()
        self._build_logs_page()

    def _card(self, parent: tk.Widget, title: str = "") -> tk.Frame:
        outer = tk.Frame(
            parent,
            bg=C_CARD,
            highlightbackground=C_CARD_BORDER,
            highlightthickness=1,
            padx=16,
            pady=14,
        )
        if title:
            tk.Label(outer, text=title, bg=C_CARD, fg=C_GOLD_BRIGHT, font=FONT_H2, anchor="w").pack(
                fill="x", pady=(0, 8)
            )
        return outer

    def _switch_page(self, key: str) -> None:
        self._active_nav = key
        for k, frame in self._pages.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(bg=C_CARD, fg=C_GOLD_BRIGHT)
            else:
                btn.configure(bg=C_SIDEBAR, fg=C_TEXT)

    # --------------------------------------------------------------- page: home
    def _build_home_page(self) -> None:
        page = tk.Frame(self.content, bg=C_BG)
        self._pages["home"] = page

        tk.Label(page, text="幻想真境剧诗 · 双脑指挥台", bg=C_BG, fg=C_TEXT, font=FONT_TITLE, anchor="w").pack(
            fill="x", pady=(0, 14)
        )

        # Hero launch card
        hero = self._card(page)
        hero.pack(fill="x", pady=(0, 14))

        row = tk.Frame(hero, bg=C_CARD)
        row.pack(fill="x")
        left = tk.Frame(row, bg=C_CARD)
        left.pack(side="left", fill="x", expand=True)
        self.lbl_run_status = tk.Label(
            left, text="● 待机中 · 点击右侧一键启动三线程双脑浮窗", bg=C_CARD, fg=C_CYAN, font=FONT_H2, anchor="w"
        )
        self.lbl_run_status.pack(fill="x")
        tk.Label(
            left,
            text="小脑毫秒级盯战斗键帽与冷却；大脑后台异步 OCR + DeepSeek 实时演算选卡与配队。",
            bg=C_CARD,
            fg=C_MUTED,
            font=FONT_SMALL,
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        self.btn_toggle_overlay = tk.Button(
            row,
            text="▶ 启动浮窗",
            bg=C_GOLD,
            fg="#121622",
            activebackground=C_GOLD_BRIGHT,
            font=FONT_H2,
            padx=20,
            pady=10,
            bd=0,
            cursor="hand2",
            command=self.toggle_overlay,
        )
        self.btn_toggle_overlay.pack(side="right", padx=(12, 0))

        # Quick action strip
        qrow = tk.Frame(hero, bg=C_CARD)
        qrow.pack(fill="x", pady=(12, 0))
        tk.Button(
            qrow,
            text="刷新状态",
            bg=C_BTN,
            fg=C_TEXT,
            activebackground=C_BTN_HOVER,
            font=FONT_SMALL,
            padx=12,
            pady=6,
            bd=0,
            cursor="hand2",
            command=self._refresh_all,
        ).pack(side="left")

        # 2x2 status grid
        grid = tk.Frame(page, bg=C_BG)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        c1 = self._card(grid, "当期赛季（自动最新）")
        c1.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))
        self.lbl_season_summary = tk.Label(c1, text="加载中...", bg=C_CARD, fg=C_TEXT, font=FONT_BODY, justify="left", anchor="w")
        self.lbl_season_summary.pack(fill="x")

        c2 = self._card(grid, "大脑网关状态")
        c2.grid(row=0, column=1, sticky="nsew", padx=(8, 0), pady=(0, 8))
        self.lbl_gateway_summary = tk.Label(c2, text="加载中...", bg=C_CARD, fg=C_TEXT, font=FONT_BODY, justify="left", anchor="w")
        self.lbl_gateway_summary.pack(fill="x")

        c3 = self._card(grid, "多账号本地库 (accounts.db)")
        c3.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(8, 0))
        self.lbl_account_summary = tk.Label(c3, text="加载中...", bg=C_CARD, fg=C_TEXT, font=FONT_BODY, justify="left", anchor="w")
        self.lbl_account_summary.pack(fill="x")

        c4 = self._card(grid, "实机热键与画面要求")
        c4.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(8, 0))
        tk.Label(
            c4,
            text="• 画面：1920×1080 (16:9) 窗口化，关闭 HDR\n• 按住 Alt：点击展开/折叠大脑详细理由\n• F9 识别 · F10/F11：当前幕次 +1 / -1（自动推幕兜底）",
            bg=C_CARD,
            fg=C_MUTED,
            font=FONT_SMALL,
            justify="left",
            anchor="w",
        ).pack(fill="x")

    # ----------------------------------------------------------- page: accounts
    def _build_accounts_page(self) -> None:
        page = tk.Frame(self.content, bg=C_BG)
        self._pages["accounts"] = page
        tk.Label(page, text="账号与角色库（按 UID 隔离）", bg=C_BG, fg=C_TEXT, font=FONT_TITLE, anchor="w").pack(
            fill="x", pady=(0, 12)
        )

        card = self._card(page, "快速导入与绑定")
        card.pack(fill="x", pady=(0, 12))

        form = tk.Frame(card, bg=C_CARD)
        form.pack(fill="x")
        tk.Label(form, text="UID：", bg=C_CARD, fg=C_TEXT, font=FONT_BODY).grid(row=0, column=0, sticky="w", pady=4)
        self.var_uid = tk.StringVar()
        tk.Entry(form, textvariable=self.var_uid, bg=C_BG, fg=C_TEXT, insertbackground=C_TEXT, bd=0, width=20, font=FONT_BODY).grid(
            row=0, column=1, sticky="w", padx=(6, 16), ipady=4
        )
        tk.Label(form, text="好友助演（可选）：", bg=C_CARD, fg=C_TEXT, font=FONT_BODY).grid(row=0, column=2, sticky="w")
        self.var_friend = tk.StringVar()
        tk.Entry(form, textvariable=self.var_friend, bg=C_BG, fg=C_TEXT, insertbackground=C_TEXT, bd=0, width=18, font=FONT_BODY).grid(
            row=0, column=3, sticky="w", padx=(6, 0), ipady=4
        )

        btns = tk.Frame(card, bg=C_CARD)
        btns.pack(fill="x", pady=(10, 0))
        tk.Button(
            btns, text="选择 GOOD.json 导入", bg=C_GOLD, fg="#121622", font=FONT_SMALL, padx=14, pady=6, bd=0, cursor="hand2",
            command=self._import_good_dialog
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            btns, text="自动扫描最新 GOOD.json", bg=C_BTN, fg=C_TEXT, font=FONT_SMALL, padx=14, pady=6, bd=0, cursor="hand2",
            command=self._auto_discover_good
        ).pack(side="left")

        list_card = self._card(page, "已保存账号列表")
        list_card.pack(fill="both", expand=True)
        self.txt_accounts = scrolledtext.ScrolledText(
            list_card, bg=C_BG, fg=C_TEXT, font=FONT_MONO, bd=0, height=12, state="disabled"
        )
        self.txt_accounts.pack(fill="both", expand=True)

    # ------------------------------------------------------------ page: gateway
    def _build_gateway_page(self) -> None:
        page = tk.Frame(self.content, bg=C_BG)
        self._pages["gateway"] = page
        tk.Label(page, text="大脑与 DeepSeek 网关配置", bg=C_BG, fg=C_TEXT, font=FONT_TITLE, anchor="w").pack(
            fill="x", pady=(0, 12)
        )

        card = self._card(page, "仅需配置 1 个 API Key（保存于本机 data/config.json，不入 Git）")
        card.pack(fill="x", pady=(0, 12))

        self.var_base_url = tk.StringVar()
        self.var_model = tk.StringVar()
        self.var_api_key = tk.StringVar()

        fields = [
            ("API Base URL：", self.var_base_url, ""),
            ("模型名称：", self.var_model, ""),
            ("DEEPSEEK_API_KEY：", self.var_api_key, "*"),
        ]
        for r, (lbl, var, show_ch) in enumerate(fields):
            tk.Label(card, text=lbl, bg=C_CARD, fg=C_TEXT, font=FONT_BODY, anchor="w").pack(fill="x", pady=(6 if r else 0, 2))
            tk.Entry(
                card, textvariable=var, show=show_ch, bg=C_BG, fg=C_TEXT, insertbackground=C_TEXT, bd=0, font=FONT_MONO
            ).pack(fill="x", ipady=6)

        btns = tk.Frame(card, bg=C_CARD)
        btns.pack(fill="x", pady=(14, 0))
        tk.Button(
            btns, text="保存配置", bg=C_GOLD, fg="#121622", font=FONT_BODY, padx=16, pady=6, bd=0, cursor="hand2",
            command=self._save_gateway_form
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            btns, text="测试网关连通性（耗额度）", bg=C_BTN, fg=C_CYAN, font=FONT_SMALL, padx=14, pady=6, bd=0, cursor="hand2",
            command=lambda: self._run_script_async(["scripts/self_check_live.py", "--online"])
        ).pack(side="left")

    # ------------------------------------------------------------- page: season
    def _build_season_page(self) -> None:
        page = tk.Frame(self.content, bg=C_BG)
        self._pages["season"] = page
        tk.Label(page, text="赛季静态表（动态注入，不写死月份）", bg=C_BG, fg=C_TEXT, font=FONT_TITLE, anchor="w").pack(
            fill="x", pady=(0, 12)
        )

        bar = tk.Frame(page, bg=C_BG)
        bar.pack(fill="x", pady=(0, 10))
        tk.Button(
            bar, text="从 Snap.Metadata 同步最新赛季", bg=C_GOLD, fg="#121622", font=FONT_SMALL, padx=14, pady=6, bd=0, cursor="hand2",
            command=lambda: self._run_script_async(["scripts/sync_theater_season.py", "--sync-snap", "--list"])
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            bar, text="切回自动最新", bg=C_BTN, fg=C_TEXT, font=FONT_SMALL, padx=14, pady=6, bd=0, cursor="hand2",
            command=lambda: self._run_script_async(["scripts/sync_theater_season.py", "--auto-latest", "--list"])
        ).pack(side="left")

        card = self._card(page, "当前激活赛季 Boss 与关卡明细")
        card.pack(fill="both", expand=True)
        self.txt_season = scrolledtext.ScrolledText(
            card, bg=C_BG, fg=C_TEXT, font=FONT_MONO, bd=0, state="disabled"
        )
        self.txt_season.pack(fill="both", expand=True)

    # --------------------------------------------------------------- page: logs
    def _build_logs_page(self) -> None:
        page = tk.Frame(self.content, bg=C_BG)
        self._pages["logs"] = page
        tk.Label(page, text="自检与实时运行日志", bg=C_BG, fg=C_TEXT, font=FONT_TITLE, anchor="w").pack(
            fill="x", pady=(0, 10)
        )

        bar = tk.Frame(page, bg=C_BG)
        bar.pack(fill="x", pady=(0, 10))
        tk.Button(
            bar, text="合成画面自检（不耗额度）", bg=C_BTN, fg=C_TEXT, font=FONT_SMALL, padx=12, pady=6, bd=0, cursor="hand2",
            command=lambda: self._run_script_async(["scripts/self_check_live.py"])
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            bar, text="在线网关自检（耗额度）", bg=C_GOLD, fg="#121622", font=FONT_SMALL, padx=12, pady=6, bd=0, cursor="hand2",
            command=lambda: self._run_script_async(["scripts/self_check_live.py", "--online"])
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            bar, text="清空日志", bg=C_BTN, fg=C_MUTED, font=FONT_SMALL, padx=12, pady=6, bd=0, cursor="hand2",
            command=self._clear_logs
        ).pack(side="right")

        self.txt_logs = scrolledtext.ScrolledText(
            page, bg="#0B0E17", fg=C_TEXT, font=FONT_MONO, bd=0, state="disabled"
        )
        self.txt_logs.pack(fill="both", expand=True)

    # ----------------------------------------------------------------- actions
    def _log(self, msg: str) -> None:
        self._log_queue.put(msg)

    def _drain_logs(self) -> None:
        try:
            while True:
                line = self._log_queue.get_nowait()
                self.txt_logs.configure(state="normal")
                self.txt_logs.insert("end", line.rstrip() + "\n")
                self.txt_logs.see("end")
                self.txt_logs.configure(state="disabled")
        except queue.Empty:
            pass
        if self._overlay_proc is not None and self._overlay_proc.poll() is not None:
            rc = self._overlay_proc.returncode
            self._overlay_proc = None
            self._update_overlay_button(running=False)
            self._log(f"[hub] 双脑浮窗已退出 (code={rc})")
        self.root.after(120, self._drain_logs)

    def _clear_logs(self) -> None:
        self.txt_logs.configure(state="normal")
        self.txt_logs.delete("1.0", "end")
        self.txt_logs.configure(state="disabled")

    def _refresh_all(self) -> None:
        # Season info
        self.season_db = SeasonDatabase()
        sec = self.season_db.get_active_season()
        elems = " / ".join(sec.elements) if sec.elements else "未指定"
        boss_count = sum(1 for st in sec.stages if st.is_boss)
        self.lbl_season_summary.configure(
            text=f"{sec.display_name or sec.season_id}\n限定元素：{elems}\n已收录 {len(sec.stages)} 关（含 {boss_count} 场 Boss/圣牌）"
        )
        season_lines = [
            f"赛季 ID：{sec.season_id} | 名称：{sec.display_name} | 限定元素：{elems}",
            "-" * 60,
        ]
        for st in sec.stages:
            tag = "[BOSS]" if st.is_boss else "[普通]"
            acts = ",".join(str(a) for a in st.act_range)
            season_lines.append(f"{tag} 第{acts}幕 · {st.title_zh}")
            if st.quick_tip:
                season_lines.append(f"       机制提示：{st.quick_tip}")
        self._set_text(self.txt_season, "\n".join(season_lines))

        # Gateway info
        cfg = load_local_config(self.config_path)
        base_url = cfg.get("DEEPSEEK_BASE_URL") or DEFAULT_DEEPSEEK_BASE_URL
        model = cfg.get("DEEPSEEK_MODEL") or DEFAULT_DEEPSEEK_MODEL
        has_key = bool(cfg.get("DEEPSEEK_API_KEY"))
        self.var_base_url.set(base_url)
        self.var_model.set(model)
        if not self.var_api_key.get() and has_key:
            self.var_api_key.set(cfg.get("DEEPSEEK_API_KEY", ""))
        self.lbl_gateway_summary.configure(
            text=(
                f"状态：{'已配置在线模型' if has_key else '未配置 Key，暂无规划建议'}\n"
                f"模型：{model}\n"
                f"网关：{base_url}"
            ),
            fg=(C_GREEN if has_key else C_GOLD_BRIGHT),
        )

        # Accounts info
        accts = self.store.list_accounts()
        if accts:
            active = self.store.get_active_uid()
            first = next((a for a in accts if a.uid == active), accts[0])
            if not self.var_uid.get() and active:
                self.var_uid.set(active)
            self.lbl_account_summary.configure(
                text=f"已存账号：{len(accts)} 个\n最近活跃 UID：{first.uid}\n角色数：{len(first.characters)} | 练度档位：{first.investment_tier}"
            )
            lines = []
            for a in accts:
                lines.append(
                    f"UID {a.uid} | 角色 {len(a.characters)} 名 | 档位 {a.investment_tier} | 助演 {a.friend_support_key or '-'} | 更新 {a.last_synced_at}"
                )
            self._set_text(self.txt_accounts, "\n".join(lines))
        else:
            self.lbl_account_summary.configure(
                text="暂未导入账号\n上游戏后将自动识别右下角 UID，或前往「账号与角色」导入 GOOD.json"
            )
            self._set_text(self.txt_accounts, "（当前数据库为空，点击上方按钮导入 GOOD.json 或直接进游戏自动识别 UID）")

    @staticmethod
    def _set_text(widget: scrolledtext.ScrolledText, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def _update_overlay_button(self, *, running: bool) -> None:
        if running:
            self.btn_toggle_overlay.configure(text="■ 停止双脑浮窗", bg=C_RED, fg="#121622")
            self.lbl_run_status.configure(text="● 运行中 · 三线程双脑浮窗已挂载到游戏画面", fg=C_GREEN)
        else:
            self.btn_toggle_overlay.configure(text="▶ 启动浮窗", bg=C_GOLD, fg="#121622")
            self.lbl_run_status.configure(text="● 待机中 · 点击右侧一键启动三线程双脑浮窗", fg=C_CYAN)

    def toggle_overlay(self) -> None:
        if self._overlay_proc is not None and self._overlay_proc.poll() is None:
            self._stop_overlay()
            return
        cmd = [_python_exe(), "-u", str(REPO_ROOT / "scripts" / "run_overlay_v2.py"), "--mode", "live", "--no-prompt"]
        if self.var_uid.get().strip():
            cmd.extend(["--uid", self.var_uid.get().strip()])
        if self.var_friend.get().strip():
            cmd.extend(["--friend", self.var_friend.get().strip()])
        self._start_overlay_proc(cmd)

    def _start_overlay_proc(self, cmd: list[str]) -> None:
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except Exception as exc:
            messagebox.showerror("启动失败", str(exc))
            return
        self._overlay_proc = proc
        self._update_overlay_button(running=True)
        self._log(f"[hub] 已启动：{' '.join(cmd)}")
        threading.Thread(target=self._pipe_reader, args=(proc,), daemon=True).start()

    def _pipe_reader(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            self._log(line.rstrip())

    def _stop_overlay(self) -> None:
        proc = self._overlay_proc
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._overlay_proc = None
        self._update_overlay_button(running=False)
        self._log("[hub] 已停止双脑浮窗")

    def _save_gateway_form(self) -> None:
        key = self.var_api_key.get().strip()
        if not key:
            messagebox.showwarning("提示", "请先填写 DEEPSEEK_API_KEY。")
            return
        from .games.genshin_theater.ai_presets import validate_online_gateway, resolve_provider_id
        base_url = self.var_base_url.get().strip()
        model = self.var_model.get().strip()
        error = validate_online_gateway(base_url, model)
        if error:
            messagebox.showwarning("配置无效", error)
            return
        save_local_api_key(
            key,
            base_url=base_url,
            model=model,
            provider=resolve_provider_id(base_url=base_url),
            config_path=self.config_path,
        )
        self._log("[hub] 网关配置已保存至 data/config.json（已脱敏）")
        self._refresh_all()
        messagebox.showinfo("已保存", "配置已写入本机 data/config.json。")

    def _import_good_dialog(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 GOOD JSON 导出文件",
            filetypes=[("GOOD JSON", "*.json"), ("All Files", "*.*")],
        )
        if not path:
            return
        self._import_local_good(path)

    def _auto_discover_good(self) -> None:
        self._import_local_good()

    def _import_local_good(self, path=None) -> None:
        uid = self.var_uid.get().strip() or self.store.get_active_uid()
        if not uid:
            messagebox.showinfo("请先核对账号", "请先填写游戏 UID 或在控制中心核对当前账号。")
            return
        result = self.store.auto_import_good(uid=uid, good_path=path,
                                             friend_support_key=self.var_friend.get().strip())
        if result["status"] not in ("imported","unchanged"):
            messagebox.showerror("未导入", result["message"])
            return
        from .games.genshin_theater.account_sync import save_sync_result
        save_sync_result(self.store, uid, result)
        self._refresh_all()
        messagebox.showinfo("本地账号", result["message"])

    def _run_script_async(self, rel_args: list[str], *, refresh_after: bool = False) -> None:
        self._switch_page("logs")
        cmd = [_python_exe(), "-u", str(REPO_ROOT / rel_args[0]), *rel_args[1:]]
        self._log(f"[task] 运行：{' '.join(rel_args)}")

        def _worker() -> None:
            env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(REPO_ROOT),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._log(line.rstrip())
                rc = proc.wait()
                self._log(f"[task] 完成 (exit={rc})")
            except Exception as exc:
                self._log(f"[task] 异常：{exc}")
            if refresh_after:
                self.root.after(0, self._refresh_all)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close(self) -> None:
        self._stop_overlay()
        self.root.destroy()

    def run(self, *, auto_close_s: float = 0.0) -> None:
        if auto_close_s > 0:
            self.root.after(int(auto_close_s * 1000), self._on_close)
        self.root.mainloop()
