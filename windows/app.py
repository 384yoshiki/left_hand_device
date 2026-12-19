import copy
import ctypes
import os
import queue
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import psutil
import serial
from serial.tools import list_ports
import win32api
import win32gui
import win32process

from mapping import LABELS, MODS, KEYS, MOUSE_LEFT
from actions import (BASE, Playback, details, summary, parse_steps, steps_text,
                     validate_action, load_settings, save_settings)

CONFIG = Path(os.environ["APPDATA"]) / "LeftPad" / "settings.json"
EXTENDED = {33,34,35,36,37,38,39,40,45,46,91,173,174,175,179}


def foreground():
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if pid == os.getpid():
        return None
    try:
        return psutil.Process(pid).name().casefold()
    except (psutil.Error, OSError):
        return None


def emit(vk, down):
    if vk == MOUSE_LEFT:
        win32api.mouse_event(0x0002 if down else 0x0004, 0, 0, 0, 0)
        return
    flags = (1 if vk in EXTENDED else 0) | (0 if down else 2)
    win32api.keybd_event(vk, ctypes.windll.user32.MapVirtualKeyW(vk, 0), flags, 0)


def emit_wheel(steps):
    win32api.mouse_event(0x0800, 0, 0, int(steps) * 120, 0)


def listen(port, stop, messages, get_profiles):
    held = Playback(emit, lambda: (win32gui.GetForegroundWindow(), foreground()),
                    cursor=win32api.GetCursorPos, wheel=emit_wheel)
    while not stop.is_set():
        try:
            messages.put(("status", f"{port} 接続中…"))
            with serial.Serial(port, 115200, timeout=0.01) as conn:
                live = False
                pending = bytearray()
                last = time.monotonic()
                while not stop.is_set():
                    chunk = conn.read(max(1, min(conn.in_waiting, 1024)))
                    pending.extend(chunk)
                    while b"\n" in pending and not stop.is_set():
                        line, _, pending = pending.partition(b"\n")
                        words = line.decode("ascii", "ignore").split()
                        if words == ["LP1", "ALIVE"]:
                            last = time.monotonic()
                            if not live:
                                messages.put(("status", f"{port} 接続済み"))
                            live = True
                        if not live or len(words) != 3 or words[0] != "LP1" or not words[1].isdigit():
                            continue
                        idx, action = int(words[1]), words[2]
                        if not 0 <= idx < 21:
                            continue
                        if idx < 15 and action == "U":
                            held.release(idx)
                        elif action == ("D" if idx < 15 else "T"):
                            target = foreground()
                            maps = get_profiles()
                            profile = target if target in maps else BASE
                            messages.put(("input", f"{LABELS[idx]}  →  {target or '設定画面など'}"))
                            if target:
                                held.press(idx, maps[profile][idx],
                                           (win32gui.GetForegroundWindow(), target), tap=action == "T")
                    if not stop.is_set():
                        held.tick()
                    if len(pending) > 512:
                        pending.clear()
                    if time.monotonic() - last > (2 if live else 5):
                        raise IOError("応答なし。発信COMと電源を確認")
        except Exception as err:
            messages.put(("status", f"{port}  {err}（再試行待ち）"))
        finally:
            held.clear()
        stop.wait(2)


def load():
    return load_settings(CONFIG)


class App:
    def __init__(self, root):
        self.root = root
        self.maps, saved_port = load()
        self.worker = self.stop = None
        self.messages = queue.Queue()
        root.title("LeftPad  割り当て設定")
        box = ttk.Frame(root, padding=12)
        box.pack(fill="both", expand=True)
        row = ttk.Frame(box)
        row.pack(fill="x")
        self.port = ttk.Combobox(row, width=10)
        self.port.pack(side="left")
        self.refresh()
        if saved_port:
            self.port.set(saved_port)
        ttk.Button(row,text="ポート更新",command=self.refresh).pack(side="left")
        self.connect_btn = ttk.Button(row,text="接続",command=self.toggle)
        self.connect_btn.pack(side="left")
        self.status = tk.StringVar(value="未接続")
        ttk.Label(box,textvariable=self.status,wraplength=540).pack(anchor="w",pady=4)
        row = ttk.Frame(box)
        row.pack(fill="x",pady=4)
        self.profile = ttk.Combobox(row, state="readonly", values=list(self.maps), width=27)
        self.profile.set(BASE)
        self.profile.pack(side="left")
        self.profile.bind("<<ComboboxSelected>>",lambda _: self.show())
        ttk.Button(row,text="アプリの .exe を追加",command=self.add).pack(side="left")
        ttk.Button(row,text="設定をコピー…",command=self.copy_profile).pack(side="left")
        self.delete_btn = ttk.Button(row,text="アプリを削除…",command=self.delete_profile)
        self.delete_btn.pack(side="left")
        table = ttk.Frame(box)
        table.pack(fill="both",expand=True)
        self.tree = ttk.Treeview(table, columns=("input","name","chord"),show="headings",height=15,selectmode="browse")
        for col,title in (("input","基板の操作"),("name","名前"),("chord","割り当て")):
            self.tree.heading(col,text=title)
            self.tree.column(col,width=215)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.tree.pack(fill="both",expand=True)
        self.tree.bind("<<TreeviewSelect>>",lambda _: self.select())
        row = ttk.Frame(box)
        row.pack(fill="x",pady=5)
        ttk.Label(row,text="名前（任意）").pack(side="left")
        self.action_name = tk.StringVar()
        ttk.Entry(row,textvariable=self.action_name,width=30).pack(side="left",padx=5)
        self.mode = ttk.Combobox(row,values=["同時押し・長押し", "順次入力マクロ", "ホバーパン（クリスタ）", "ホバーズーム（クリスタ）"],state="readonly",width=24)
        self.mode.pack(side="left")
        self.mode.bind("<<ComboboxSelected>>",lambda _: self.mode_changed())
        self.chord_box = ttk.Frame(box)
        row = self.chord_box
        self.mods = {name:tk.BooleanVar() for name in MODS}
        for name,var in self.mods.items():
            ttk.Checkbutton(row,text=name,variable=var,command=self.build_chord).pack(side="left")
        self.key = ttk.Combobox(row,values=["—",*KEYS],width=12,state="readonly")
        self.key.pack(side="left",padx=5)
        self.key.bind("<<ComboboxSelected>>",lambda _: self.build_chord())
        self.chord = tk.StringVar()
        ttk.Entry(row,textvariable=self.chord,width=24).pack(side="left")
        self.macro_box = ttk.Frame(box)
        ttk.Label(self.macro_box,text="1行に1入力。例: Alt / D / Tab * 3 / Enter（/ の場所で改行）\n同時押しは Ctrl+Z。キー名は下の候補と同じ表記。空行は無視します。").pack(anchor="w")
        self.steps = tk.Text(self.macro_box,height=5,width=70,undo=True)
        self.steps.pack(fill="x")
        row = ttk.Frame(self.macro_box)
        row.pack(fill="x")
        ttk.Label(row,text="キーを離してから次の入力までの間隔 (ms)").pack(side="left")
        self.interval = tk.StringVar(value="150")
        ttk.Spinbox(row,from_=10,to=5000,textvariable=self.interval,width=7).pack(side="left")
        self.step_key = ttk.Combobox(row,values=[*MODS,*KEYS],state="readonly",width=12)
        self.step_key.set("Tab")
        self.step_key.pack(side="left",padx=5)
        ttk.Button(row,text="行を追加",command=self.append_step).pack(side="left")
        self.pan_box = ttk.Frame(box)
        ttk.Label(self.pan_box,text="クリスタ専用：押している間、Space＋左クリックを保持します。\nペンをキャンバス上に浮かせてからボタンを押し、動かしてください。\n通常キー・エンコーダ押し込みに設定できます。回転には設定できません。\n実際のホバー動作はタブレットの入力設定に依存します。").pack(anchor="w")
        self.zoom_box = ttk.Frame(box)
        ttk.Label(self.zoom_box,text="クリスタ専用：押している間、ペンの上下移動をホイール入力にします。\n初期値は下で拡大・上で縮小。キャンバス上で操作してください。\nクリスタ側のホイール設定は「上で拡大・下で縮小」を前提とします。").pack(anchor="w")
        row = ttk.Frame(self.zoom_box)
        row.pack(fill="x")
        ttk.Label(row,text="1段階に必要な移動量 (画面px・小さいほど敏感)").pack(side="left")
        self.zoom_step = tk.StringVar(value="24")
        ttk.Spinbox(row,from_=4,to=200,textvariable=self.zoom_step,width=7).pack(side="left")
        self.zoom_reverse = tk.BooleanVar(value=False)
        ttk.Checkbutton(row,text="上下を反転",variable=self.zoom_reverse).pack(side="left")
        ttk.Button(box,text="選択した割り当てを保存",command=self.apply).pack(anchor="w",pady=6)
        self.input = tk.StringVar(value="キーを操作すると、ここに入力名を表示します。")
        ttk.Label(box,textvariable=self.input).pack(anchor="w")
        self.show()
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.tick()

    def refresh(self):
        ports = [p.device for p in list_ports.comports()]
        self.port["values"] = ports
        if ports and not self.port.get():
            self.port.set(ports[0])

    def commit(self, maps):
        try:
            save_settings(CONFIG, maps, self.port.get().strip())
        except (OSError, ValueError) as e:
            messagebox.showerror("保存できません",str(e))
            return False
        self.maps = maps
        return True

    def show(self):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self.delete_btn.state(["disabled"] if self.profile.get() == BASE else ["!disabled"])
        for i,(name,value) in enumerate(zip(LABELS,self.maps[self.profile.get()])):
            self.tree.insert("","end",iid=str(i),values=(name,details(value).get("name", ""),summary(value)))
        self.tree.selection_set(selected[0] if selected else "0")
        self.select()

    def select(self):
        selection = self.tree.selection()
        if not selection:
            return
        action = details(self.maps[self.profile.get()][int(selection[0])])
        self.action_name.set(action.get("name", ""))
        self.mode.current({"chord": 0, "macro": 1, "pan": 2, "zoom": 3}[action["type"]])
        self.zoom_step.set(str(action.get("step_px", 24)))
        self.zoom_reverse.set(action.get("reverse", False))
        self.steps.delete("1.0", "end")
        self.steps.insert("1.0", steps_text(action.get("steps", [])))
        self.interval.set(str(action.get("interval_ms", 150)))
        self.mode_changed()
        parts = action.get("chord", "").split("+")
        for name,var in self.mods.items():
            var.set(name in parts)
        self.key.set(next((k for k in parts if k in KEYS),"—"))
        self.chord.set(action.get("chord", ""))

    def build_chord(self):
        keys = [name for name,var in self.mods.items() if var.get()]
        if self.key.get() in KEYS:
            keys.append(self.key.get())
        self.chord.set("+".join(keys))

    def apply(self):
        selection = self.tree.selection()
        if not selection:
            return
        name = self.profile.get()
        values = self.maps[name].copy()
        try:
            action = {"name": self.action_name.get(), "type": "chord", "chord": self.chord.get().strip()}
            if self.mode.current() == 1:
                action = {"name": self.action_name.get(), "type": "macro",
                          "steps": parse_steps(self.steps.get("1.0", "end")),
                          "interval_ms": int(self.interval.get())}
            elif self.mode.current() in (2, 3):
                if int(selection[0]) >= 15:
                    raise ValueError("パン・ズームは通常キーかエンコーダの押し込みに設定してください")
                if name != "clipstudiopaint.exe":
                    raise ValueError("CLIPStudioPaint.exe のプロファイルを追加・選択してください")
                action = {"name": self.action_name.get(), "type": "pan"}
                if self.mode.current() == 3:
                    action = {"name": self.action_name.get(), "type": "zoom",
                              "step_px": int(self.zoom_step.get()), "reverse": self.zoom_reverse.get()}
            values[int(selection[0])] = validate_action(action)
        except ValueError as err:
            messagebox.showerror("割り当てを確認してください",str(err))
            return
        if self.commit({**self.maps,name:values}):
            self.show()

    def add(self):
        file = filedialog.askopenfilename(filetypes=[("Windows アプリ","*.exe")])
        if not file:
            return
        name = Path(file).name.casefold()
        if name not in self.maps and not self.commit({**self.maps,name:copy.deepcopy(self.maps[BASE])}):
            return
        self.profile["values"] = list(self.maps)
        self.profile.set(name)
        self.show()

    def mode_changed(self):
        self.chord_box.pack_forget()
        self.macro_box.pack_forget()
        self.pan_box.pack_forget()
        self.zoom_box.pack_forget()
        frame = (self.chord_box, self.macro_box, self.pan_box, self.zoom_box)[self.mode.current()]
        frame.pack(fill="x", after=self.mode.master, pady=4)

    def append_step(self):
        existing = self.steps.get("1.0", "end-1c")
        self.steps.insert("end", ("\n" if existing and not existing.endswith("\n") else "") + self.step_key.get())

    def copy_profile(self):
        source = self.profile.get()
        dialog = tk.Toplevel(self.root)
        dialog.title("プロファイルの設定をコピー")
        dialog.transient(self.root)
        ttk.Label(dialog,text=f"コピー元: {source}\n名前・マクロを含む21操作すべてをコピーします。",padding=12).pack()
        targets = [name for name in self.maps if name != source]
        target = ttk.Combobox(dialog,values=targets,state="readonly",width=35)
        target.pack(padx=12,pady=5)
        if targets:
            target.current(0)
        def execute():
            name = target.get()
            if name not in self.maps or name == source:
                return
            if not messagebox.askyesno("上書きの確認",f"{source} → {name}\nコピー先の21操作を上書きします。よろしいですか？",parent=dialog):
                return
            if self.commit({**self.maps,name:copy.deepcopy(self.maps[source])}):
                self.profile.set(name)
                self.show()
                dialog.destroy()
        ttk.Button(dialog,text="コピーして上書き",command=execute,state="normal" if targets else "disabled").pack(pady=10)
        dialog.grab_set()

    def delete_profile(self):
        name = self.profile.get()
        if name == BASE:
            return
        if not messagebox.askyesno("削除の確認",f"{name} のプロファイルを削除しますか？\n以後、このアプリには共通設定が使われます。"):
            return
        maps = {key:value for key,value in self.maps.items() if key != name}
        if self.commit(maps):
            self.profile["values"] = list(self.maps)
            self.profile.set(BASE)
            self.show()

    def toggle(self):
        if self.worker:
            self.stop.set()
            self.connect_btn.state(["disabled"])
            return
        port = self.port.get().strip()
        if not port or not self.commit(self.maps):
            return
        self.stop = threading.Event()
        self.worker = threading.Thread(target=listen,args=(port,self.stop,self.messages,lambda:self.maps),daemon=True)
        self.worker.start()
        self.connect_btn.config(text="切断")

    def tick(self):
        while True:
            try:
                kind,msg = self.messages.get_nowait()
            except queue.Empty:
                break
            (self.status if kind=="status" else self.input).set(msg)
        if self.worker and not self.worker.is_alive():
            self.worker = None
            self.connect_btn.config(text="接続")
            self.connect_btn.state(["!disabled"])
            self.status.set("未接続")
        self.root.after(80,self.tick)

    def close(self):
        if self.worker and self.worker.is_alive():
            self.stop.set()
            self.root.withdraw()
            self.root.after(100,self.close)
        else:
            self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    try:
        App(root)
    except (OSError,ValueError,KeyError,TypeError) as e:
        messagebox.showerror("設定を読み込めません",f"{CONFIG}\n{e}")
        root.destroy()
    else:
        root.mainloop()
