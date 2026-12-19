"""Stable control IDs shared with main.cpp. A profile holds 21 chord strings."""
SW = (2, 6, 9, 13, 3, 7, 10, 14, 4, 8, 11, 15)
ENC = (1, 5, 12)
LABELS = [f"SW{n}  キー" for n in SW] + [f"E{i+1} / SW{n}  押し込み" for i,n in enumerate(ENC)]
LABELS += [f"E{i+1} / SW{n}  {direction}" for i,n in enumerate(ENC) for direction in ("右回転", "左回転")]
MODS = {"Ctrl":17, "Alt":18, "Shift":16, "Win":91}
KEYS = {c:ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"}
KEYS.update({f"F{i}":111+i for i in range(1,25)})
KEYS.update({"Space":32,"Tab":9,"Enter":13,"Esc":27,"Backspace":8,"Delete":46,
             "Insert":45,"Home":36,"End":35,"PageUp":33,"PageDown":34,
             "Left":37,"Up":38,"Right":39,"Down":40,"VolumeUp":175,"VolumeDown":174,
             "Mute":173,"PlayPause":179, **{f"OEM_{i:02X}":i for i in
             (0xBA,0xBB,0xBC,0xBD,0xBE,0xBF,0xC0,0xDB,0xDC,0xDD,0xDE,0xE2)}})
MOUSE_LEFT = 0x10000  # Internal token; never passed to keybd_event.
CODES = MODS | KEYS | {"MouseLeft": MOUSE_LEFT}
DEFAULT = ["Ctrl+Z","Ctrl+Y","Ctrl+C","Ctrl+V","B","E","Space","Tab",
           "Ctrl+A","Esc","Shift","Ctrl","Enter","Space","Mute",
           "Down","Up","Right","Left","VolumeUp","VolumeDown"]

class HeldKeys:
    def __init__(self, emit):
        self.emit = emit
        self.held = {}
        self.count = {}

    def down(self, control, chord):
        if control in self.held or not chord:
            return
        keys = [CODES[k] for k in chord.split("+")]
        self.held[control] = keys
        for key in keys:
            if key not in self.count:
                self.emit(key, True)
            self.count[key] = self.count.get(key, 0) + 1

    def up(self, control):
        for key in reversed(self.held.pop(control, [])):
            self.count[key] -= 1
            if self.count[key] == 0:
                self.emit(key, False)
                del self.count[key]

    def clear(self):
        for control in list(reversed(self.held)):
            self.up(control)
