"""Minimal line-preserving editing of XDG ini-style files (mimeapps.list, .desktop entries):
only the touched key changes, comments, order and other groups stay as they are."""
from __future__ import annotations


def read_group(text: str, group: str) -> dict[str, str]:
    """Keys of [group] (first occurrence of each key wins, like the XDG spec)."""
    out: dict[str, str] = {}
    current = None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("["):
            current = s[1:-1] if s.endswith("]") else None
            continue
        if current == group and "=" in s:
            k, v = s.split("=", 1)
            out.setdefault(k.strip(), v.strip())
    return out


def groups(text: str) -> list[str]:
    return [s.strip()[1:-1] for s in text.splitlines() if s.strip().startswith("[") and s.strip().endswith("]")]


def remove_group(text: str, group: str) -> str:
    """Drop [group] and its keys (plus the blank lines before the next group)."""
    out, skip = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            skip = s == f"[{group}]"
        if not skip:
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n" if out else ""


def set_key(text: str, group: str, key: str, value: str | None) -> str:
    """Set (or with None, delete) `key` in [group], creating the group at the end if needed."""
    lines = text.splitlines()
    start = end = None
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("["):
            if start is not None and end is None:
                end = i
            if s == f"[{group}]" and start is None:
                start = i
    if start is None:
        if value is None:
            return text
        while lines and not lines[-1].strip():
            lines.pop()
        if lines:
            lines.append("")
        lines += [f"[{group}]", f"{key}={value}"]
        return "\n".join(lines) + "\n"
    end = len(lines) if end is None else end
    for i in range(start + 1, end):
        s = lines[i].strip()
        if "=" in s and not s.startswith("#") and s.split("=", 1)[0].strip() == key:
            if value is None:
                del lines[i]
            else:
                lines[i] = f"{key}={value}"
            return "\n".join(lines) + "\n"
    if value is not None:
        last = end  # after the group's last non-blank line
        while last > start + 1 and not lines[last - 1].strip():
            last -= 1
        lines.insert(last, f"{key}={value}")
    return "\n".join(lines) + "\n"
