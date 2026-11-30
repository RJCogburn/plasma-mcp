"""Regenerate plasma_mcp/qtkeys.py from Qt (dev-time only; needs PyQt6, e.g. /usr/bin/python3).

    /usr/bin/python3 scripts/gen_qtkeys.py > plasma_mcp/qtkeys.py
"""
from PyQt6.QtCore import Qt, QT_VERSION_STR
from PyQt6.QtGui import QKeySequence

PT = QKeySequence.SequenceFormat.PortableText
skip = {"Key_unknown", "Key_AltGr",
        "Key_CapsLock", "Key_NumLock", "Key_ScrollLock", "Key_Super_L", "Key_Super_R",
        "Key_Hyper_L", "Key_Hyper_R", "Key_Mode_switch"}
keys = {}
for k in Qt.Key:
    if k.name in skip:
        continue
    name = QKeySequence(k.value).toString(PT)
    if name and name not in keys and QKeySequence.fromString(name, PT)[0].toCombined() == k.value:
        keys[name] = k.value
mods = {"Meta": Qt.KeyboardModifier.MetaModifier.value, "Ctrl": Qt.KeyboardModifier.ControlModifier.value,
        "Alt": Qt.KeyboardModifier.AltModifier.value, "Shift": Qt.KeyboardModifier.ShiftModifier.value,
        "Num": Qt.KeyboardModifier.KeypadModifier.value}
# Qt's PortableText modifier order, read off a combination with all of them
allmods = sum(mods.values()) | Qt.Key.Key_A.value
order = QKeySequence(allmods).toString(PT).split("+")[:-1]
print(f'"""Qt key names <-> codes, generated from Qt {QT_VERSION_STR} by scripts/gen_qtkeys.py. Do not edit."""')
print(f"MODIFIERS = {dict((m, mods[m]) for m in order)!r}")
print("KEYS = {")
for n, v in keys.items():
    print(f"    {n!r}: {v:#x},")
print("}")
