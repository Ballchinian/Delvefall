#an entry: 1. **Anchor:** Murder - `Destroy target creature.` **NOT:** Day of Judgment - `Destroy all creatures.`

import os
import re

EXAMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "exams")

ENTRY = re.compile(r"^\d+\.\s*$")
FIELD = re.compile(r"^\s+\*\*(.+?):\*\*\s*(.*?)\s*$")
NOTE = re.compile(r"^\s+\*(?!\*)(.+?)\*\s*$")
HEAD = re.compile(r"^##\s+(.+?)\s*$")


def path(name):
    return os.path.join(EXAMS, name + ".md")


def read(name):
    sections, cur, entry = {}, None, None
    with open(path(name), encoding="utf-8") as f:
        for line in f:
            h = HEAD.match(line)
            if h:
                cur = h.group(1)
                sections.setdefault(cur, [])
                entry = None
                continue
            if ENTRY.match(line):
                entry = {"fields": {}, "note": ""}
                if cur is not None:
                    sections[cur].append(entry)
                continue
            if entry is None:
                continue
            m = FIELD.match(line)
            if m:
                entry["fields"][m.group(1)] = m.group(2)
                continue
            m = NOTE.match(line)
            if m:
                entry["note"] = m.group(1)
    return sections


def card_lines(value):
    #a card can quote several lines
    name, _, rest = value.partition(" - ")
    lines = re.findall(r"`([^`]*)`", rest)
    return name.strip(), lines


def card_only(value):
    return value.split(" - ")[0].strip()
