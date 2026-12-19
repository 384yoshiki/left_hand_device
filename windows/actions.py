"""Settings validation and non-blocking macro playback; no Windows dependencies."""
import copy
import json
import time
from collections import deque
from mapping import CODES, DEFAULT, HeldKeys

BASE = "共通"


def chord_valid(value):
    return (isinstance(value, str) and
            (not value or (all(k in CODES for k in value.split("+")) and
                           len(set(value.split("+"))) == len(value.split("+")))))


def validate_action(value):
    # Legacy strings stay strings, including modifier-only and empty assignments.
    if isinstance(value, str):
        if not chord_valid(value):
            raise ValueError("同時押しのキー名が不正です")
        return value
    if not isinstance(value, dict):
        raise ValueError("割り当ての形式が不正です")
    if not isinstance(value.get("name", ""), str) or len(value.get("name", "")) > 100:
        raise ValueError("名前は100文字以内で指定してください")
    if value.get("type") == "chord":
        if not chord_valid(value.get("chord")):
            raise ValueError("同時押しのキー名が不正です")
    elif value.get("type") == "pan":
        pass
    elif value.get("type") == "zoom":
        if type(value.get("step_px", 24)) is not int or not 4 <= value.get("step_px", 24) <= 200:
            raise ValueError("ズームの移動量は4〜200pxで指定してください")
        if type(value.get("reverse", False)) is not bool:
            raise ValueError("ズーム方向の設定が不正です")
    elif value.get("type") == "macro":
        delay = value.get("interval_ms")
        steps = value.get("steps")
        if type(delay) is not int or not 10 <= delay <= 5000:
            raise ValueError("入力間隔は10〜5000msで指定してください")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 100:
            raise ValueError("マクロは1〜100行で指定してください")
        total = 0
        for step in steps:
            if (not isinstance(step, dict) or not step.get("chord") or
                    not chord_valid(step.get("chord")) or
                    type(step.get("repeat")) is not int or not 1 <= step["repeat"] <= 100):
                raise ValueError("マクロの各行は キー または キー * 回数（1〜100）で指定してください")
            total += step["repeat"]
        if total > 500:
            raise ValueError("マクロは繰り返しを含め500入力以内にしてください")
    else:
        raise ValueError("入力方式が不正です")
    return copy.deepcopy(value)


def details(value):
    if isinstance(value, str):
        return {"type": "chord", "name": "", "chord": value}
    return copy.deepcopy(value)


def parse_steps(text):
    steps = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("*")
        if len(parts) > 2:
            raise ValueError("各行は Tab * 3 のように指定してください")
        try:
            repeat = int(parts[1].strip()) if len(parts) == 2 else 1
        except ValueError:
            raise ValueError("繰り返し回数は整数で指定してください") from None
        steps.append({"chord": parts[0].strip(), "repeat": repeat})
    return steps


def steps_text(steps):
    return "\n".join(s["chord"] + (f" * {s['repeat']}" if s["repeat"] != 1 else "") for s in steps)


def summary(value):
    action = details(value)
    if action["type"] == "pan":
        return "ホバーパン（Space＋左クリックを保持）"
    if action["type"] == "zoom":
        direction = "上で拡大" if action.get("reverse", False) else "下で拡大"
        return f"ホバーズーム（{direction}・{action.get('step_px', 24)}px/段階）"
    if action["type"] == "chord":
        return action["chord"] or "割り当てなし"
    return f"順次: {steps_text(action['steps']).replace(chr(10), ' → ')} ({action['interval_ms']}ms)"


def validate_profiles(profiles):
    if not isinstance(profiles, dict) or BASE not in profiles:
        raise ValueError("共通プロファイルがありません")
    for name, values in profiles.items():
        if not isinstance(name, str) or not name or not isinstance(values, list) or len(values) != 21:
            raise ValueError("各プロファイルには21個の割り当てが必要です")
        for value in values:
            validate_action(value)
    return copy.deepcopy(profiles)


def load_settings(path):
    if not path.exists():
        return {BASE: DEFAULT.copy()}, ""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("port", ""), str):
        raise ValueError("設定ファイルの形式が不正です")
    return validate_profiles(data.get("profiles")), data.get("port", "")


def save_settings(path, profiles, port):
    profiles = validate_profiles(profiles)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep an exact copy of the original before the first save by this version.
    backup = path.with_name("settings.before-macros.json")
    if path.exists() and not backup.exists():
        with backup.open("xb") as stream:
            stream.write(path.read_bytes())
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"version": 2, "profiles": profiles, "port": port},
                               ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


class Playback:
    """Runs on the serial reader thread. No sleeps, so releases/heartbeats keep flowing."""
    def __init__(self, emit, focus, clock=time.monotonic, cursor=None, wheel=None):
        self.held = HeldKeys(emit)
        self.focus = focus
        self.clock = clock
        self.pressed = set()
        self.pending = deque()
        self.active = None
        self.macro_key = "macro"
        self.pans = {}
        self.cursor = cursor
        self.wheel = wheel
        self.zoom = None

    def press(self, control, value, target, tap=False):
        if not tap and control in self.pressed:
            return
        if not tap:
            self.pressed.add(control)
        action = details(value)
        if action["type"] == "zoom":
            if tap or target[1] != "clipstudiopaint.exe" or not self.cursor or not self.wheel:
                return
            self.cancel_macros()
            self.cancel_pans()
            self.cancel_zoom()
            if self.held.count or self.focus() != target:
                return
            self.zoom = {"control": control, "target": target, "y": self.cursor()[1],
                         "remainder": 0, "step": action.get("step_px", 24),
                         "sign": -1 if action.get("reverse", False) else 1,
                         "due": self.clock()}
        elif action["type"] == "pan":
            # Require a physical held button and isolate this app-specific drag.
            if tap or target[1] != "clipstudiopaint.exe":
                return
            self.cancel_macros()
            self.cancel_zoom()
            if self.held.count or self.focus() != target:
                return
            self.held.down(control, "Space+MouseLeft")
            self.pans[control] = target
        elif action["type"] == "chord":
            self.cancel_zoom()
            self.cancel_pans()
            self.cancel_macros()
            self.held.down(control, action["chord"])
            if tap:
                self.held.up(control)
        elif len(self.pending) < 16:
            self.pending.append((action, target))

    def release(self, control):
        self.pressed.discard(control)
        if self.zoom and self.zoom["control"] == control:
            self.cancel_zoom()
        self.pans.pop(control, None)
        self.held.up(control)

    def cancel_pans(self):
        for control in list(self.pans):
            self.held.up(control)
        self.pans.clear()

    def cancel_zoom(self):
        self.zoom = None

    def tick_zoom(self, now):
        state = self.zoom
        if not state:
            return
        if self.focus() != state["target"]:
            self.cancel_zoom()
            return
        y = self.cursor()[1]
        delta = y - state["y"]
        state["y"] = y
        # Ignore large cursor jumps, e.g. when the pen re-enters proximity.
        if abs(delta) > 250:
            state["remainder"] = 0
            return
        state["remainder"] += delta
        if now < state["due"]:
            return
        count = int(state["remainder"] / state["step"])
        state["remainder"] -= count * state["step"]
        count = max(-3, min(3, count))
        if count:
            self.wheel(count * state["sign"])
            state["due"] = now + 0.03

    def cancel_macros(self):
        self.pending.clear()
        self.held.up(self.macro_key)
        self.active = None

    def tick(self):
        now = self.clock()
        self.tick_zoom(now)
        if self.pans and any(self.focus() != target for target in self.pans.values()):
            self.cancel_pans()
        if self.active and self.focus() != self.active["target"]:
            self.cancel_macros()
        if not self.active and self.pending and not self.held.count and not self.zoom:
            action, target = self.pending.popleft()
            if self.focus() != target:
                self.cancel_macros()
                return
            keys = [s["chord"] for s in action["steps"] for _ in range(s["repeat"])]
            self.active = {"target": target, "keys": deque(keys), "due": now,
                           "down": False, "interval": action["interval_ms"] / 1000}
        state = self.active
        if not state or now < state["due"]:
            return
        if state["down"]:
            self.held.up(self.macro_key)
            state["down"] = False
            if not state["keys"]:
                self.active = None
            else:
                state["due"] = now + state["interval"]
        else:
            self.held.down(self.macro_key, state["keys"].popleft())
            state["down"] = True
            state["due"] = now + 0.02

    def clear(self):
        self.cancel_zoom()
        self.cancel_macros()
        self.cancel_pans()
        self.held.clear()
        self.pressed.clear()
