"""
DocFill 网页版 · 一键启动器
============================
给"不想装 Python"的同事用：双击 exe，起服务、显示地址、复制给对方，
其余什么都不用配。

设计要点：

* 不依赖浏览器之外的任何组件，界面用 Tkinter（标准库自带，打包体积小）；
* 服务跑在后台线程，关窗口即退出，不留僵尸进程；
* 端口优先用配置里的（默认 8765），被占用就顺延，避免和常用软件打架；
* 地址栏区分"本机"和"发给同事"，后者在共享模式下才会出现。
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from webapp import share, workspace as ws
from webapp.server import Handler, ThreadingHTTPServer

APP_TITLE = "DocFill 网页版"


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("0.0.0.0", port)) != 0


def _pick_port(base: int) -> int:
    for port in range(base, base + 20):
        if _port_free(port):
            return port
    raise RuntimeError(f"端口 {base}~{base + 19} 都被占用，请在设置里换一个端口")


class Launcher:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.server: ThreadingHTTPServer | None = None
        self.port = 0
        self.share_mode = False

        root.title(f"{APP_TITLE} · 本地服务")
        root.geometry("560x330")
        root.minsize(520, 310)
        root.configure(bg="#f5f6f8")

        self._build_ui()
        self._start()
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        title_font = tkfont.Font(family="Microsoft YaHei UI", size=15, weight="bold")
        base_font = tkfont.Font(family="Microsoft YaHei UI", size=10)
        small_font = tkfont.Font(family="Microsoft YaHei UI", size=9)

        tk.Label(self.root, text="DocFill 网页版", font=title_font,
                 bg="#f5f6f8", fg="#1f2937").pack(anchor="w", padx=22, pady=(18, 2))
        tk.Label(self.root, text="文档智能解析与批量填充 · 数据只保存在这台电脑上",
                 font=small_font, bg="#f5f6f8", fg="#6b7280").pack(anchor="w", padx=22)

        self.status = tk.Label(self.root, text="正在启动…", font=base_font,
                               bg="#f5f6f8", fg="#b45309")
        self.status.pack(anchor="w", padx=22, pady=(12, 8))

        box = tk.Frame(self.root, bg="#ffffff", highlightbackground="#e5e7eb",
                       highlightthickness=1)
        box.pack(fill="x", padx=20)

        self.local_var = tk.StringVar(value="—")
        self.lan_var = tk.StringVar(value="—")
        self._row(box, "本机地址", self.local_var, small_font, base_font)
        self._row(box, "发给同事", self.lan_var, small_font, base_font, lan=True)

        self.hint = tk.Label(self.root, text="", font=small_font,
                             bg="#f5f6f8", fg="#6b7280", justify="left", wraplength=510)
        self.hint.pack(anchor="w", padx=22, pady=(10, 0))

        btns = tk.Frame(self.root, bg="#f5f6f8")
        btns.pack(fill="x", padx=20, pady=14)
        self.open_btn = ttk.Button(btns, text="打开界面", command=self._open_browser)
        self.open_btn.pack(side="left")
        ttk.Button(btns, text="复制本机地址", command=lambda: self._copy(self.local_var.get())).pack(side="left", padx=8)
        self.lan_btn = ttk.Button(btns, text="复制内网地址", command=lambda: self._copy(self.lan_var.get()))
        self.lan_btn.pack(side="left")
        ttk.Button(btns, text="退出", command=self._on_close).pack(side="right")

        tk.Label(self.root,
                 text="同事要访问：需在同一局域网，且本机防火墙放行该端口（Windows 首次会弹窗，选“允许”）。",
                 font=small_font, bg="#f5f6f8", fg="#9ca3af", wraplength=510,
                 justify="left").pack(anchor="w", padx=22, pady=(0, 12))

    def _row(self, parent, label: str, var: tk.StringVar, small_font, base_font, lan: bool = False) -> None:
        row = tk.Frame(parent, bg="#ffffff")
        row.pack(fill="x", padx=12, pady=7)
        tk.Label(row, text=label, font=small_font, bg="#ffffff",
                 fg="#6b7280", width=8, anchor="w").pack(side="left")
        entry = tk.Entry(row, textvariable=var, font=base_font, bd=0,
                         bg="#f9fafb", fg="#111827", readonlybackground="#f9fafb")
        entry.configure(state="readonly")
        entry.pack(side="left", fill="x", expand=True, padx=(6, 8), ipady=4)
        btn = ttk.Button(row, text="复制", width=6,
                         command=lambda: self._copy(var.get()))
        btn.pack(side="right")
        if lan:
            self.lan_entry = entry
            self.lan_copy_btn = btn

    # ---------- 服务 ----------
    def _start(self) -> None:
        ws.ensure_dirs()
        try:
            from webapp import api
            api.init_workspace_settings()
        except Exception:
            pass

        cfg = share.load()
        self.share_mode = bool(cfg.get("share_mode"))
        base = int(cfg.get("port") or share.DEFAULT_PORT)
        port = _pick_port(base)
        host = "0.0.0.0" if self.share_mode else "127.0.0.1"

        try:
            self.server = ThreadingHTTPServer((host, port), Handler)
        except OSError as e:
            self.status.config(text=f"启动失败：{e}", fg="#b91c1c")
            return

        self.port = port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

        self.status.config(text=f"● 服务运行中（{host}:{port}）", fg="#047857")
        self.local_var.set(f"http://127.0.0.1:{port}")

        if self.share_mode:
            addrs = share.lan_addresses()
            if addrs:
                self.lan_var.set(f"http://{addrs[0]}:{port}")
                extra = f"，另有 {len(addrs) - 1} 个地址" if len(addrs) > 1 else ""
                self.hint.config(text=f"同事在浏览器输入上面的内网地址即可{extra}。"
                                      f"口令与白名单在网页【设置 → 内网共享】里调整。")
            else:
                self.lan_var.set("未检测到内网地址")
                self.hint.config(text="没有检测到局域网地址，请确认这台电脑已连上内网。")
        else:
            self.lan_var.set("未开启（网页设置里可开启）")
            self.lan_btn.state(["disabled"])
            self.hint.config(text="当前仅本机使用。要让同事访问：打开网页 → 设置 → 内网共享 → 打开开关并重启本程序。")

    # ---------- 动作 ----------
    def _open_browser(self) -> None:
        if self.port:
            webbrowser.open(f"http://127.0.0.1:{self.port}")

    def _copy(self, text: str) -> None:
        if not text or text in ("—", "未启用") or text.startswith("未开启"):
            self.status.config(text="没有可复制的地址", fg="#b45309")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.config(text=f"已复制：{text}", fg="#047857")
        self.root.after(2500, lambda: self.status.config(
            text=f"● 服务运行中（{'0.0.0.0' if self.share_mode else '127.0.0.1'}:{self.port}）",
            fg="#047857"))

    def _on_close(self) -> None:
        try:
            if self.server:
                self.server.shutdown()
                self.server.server_close()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform.startswith("win") else "clam")
    except tk.TclError:
        pass
    Launcher(root)
    root.mainloop()


if __name__ == "__main__":
    main()
