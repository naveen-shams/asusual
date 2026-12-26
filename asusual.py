#!/usr/bin/env python3
"""asusual: run a command, and hear when something about it was not as usual.

It remembers what a command normally prints. When a run differs, it says how:
a line that is new, a line that did not come, or a number far from its usual
range. It does this even when the command says it succeeded.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

__version__ = "1.0.0"

KEEP_RUNS = 20  # good runs remembered per command
LEARN_RUNS = 5  # good runs needed before a successful run is judged
ADOPT_AFTER = 3  # after this many reports, a change counts as usual
MAX_LITERALS = 20_000  # distinct lines kept word for word; the rest are kept by shape
STRICT_EXIT = 3
LINE_LIMIT = 400  # characters of one line that are kept


# ---------------------------------------------------------------------------
# Reading a line
#
# Every line is reduced twice:
#   literal  the line with its changing parts taken out: "Copied <n> files to /srv/a"
#   shape    the literal with names taken out as well:   "Copied <n> files to <path>"
# A new literal is only news if its shape is new too.
# ---------------------------------------------------------------------------

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
SECRET_HINTS = ("passw", "secret", "token", "api", "auth", "://", "gh", "sk-", "xox", "akia", "eyj")  # a quick first look
SECRET_KEY = re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-|xox[abprs]-|AKIA|eyJ)[\w.-]{12,}|(?<=://)[^/\s:@]*:[^/\s@]+(?=@)")
SECRET = re.compile(
    r"(?i)\b([\w-]{0,40}(?:password|passwd|secret|token|api[_-]?key|authorization)[\"']?\s*[=:]\s*[\"']?)"
    r"((?:bearer|basic)\s+)?[^\s\"',;]+"
)
MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
DAY = r"(?:Mon|Tue(?:s)?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?"
CLOCK = r"\d{1,2}:\d\d(?::\d\d(?:[.,]\d+)?)?(?:\ ?[AaPp][Mm]\b)?"
ZONE = r"(?:\ ?Z\b|\ ?[+-]\d\d:?\d\d\b|\ (?:UTC|GMT|[A-Z]{2,4}T)\b)?"
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"

DATE_IN_WORDS = (  # "Fri Dec 26 14:00:01 2026", "26 Dec 2026", but not "20 Dec 26": that is a file of 20 bytes
    rf"(?:{DAY},?\ +)?(?:\d{{1,2}}[\ /-]{MONTH}[\ /-]\d{{4}}|{MONTH}\ +\d{{1,2}}(?:,?\ \d{{4}})?|{MONTH}\ \d{{4}})\b"
    rf"(?:[:,\ ]\ *{CLOCK}{ZONE})?(?:\ \d{{4}}\b)?"
)
NAME_CHARACTER = r"""[^\s"'`<>()\[\]{}|,;=]"""

# The order matters: the first form that fits wins. A plain word is tried first, and the
# forms that start with a digit only where there is one, because this runs on every line.
CHANGING = re.compile(
    rf"""
    (?P<plain>(?!{MONTH}\b|{DAY}\b)[^\W\d]+(?=[\s:,)\]]*(?:\s|$)))
  | (?P<url>\b[a-z][a-z0-9+.-]*://[^\s"'<>)\]]+)
  | (?P<date>(?<!\w){DATE_IN_WORDS})
  | (?=[-+\d])(?<![\w.])(?:
        (?P<time>
            \d{{4}}[-/]\d\d[-/]\d\d(?:[T_\ ]{CLOCK}{ZONE})?
          | \d{{1,2}}/\d{{1,2}}/(?:\d{{4}}|\d\d)\b(?:,?\ {CLOCK})?
          | (?<!:){CLOCK}{ZONE}(?![\w:])
          | 1\d{{9}}(?:\d{{3}})?(?:\.\d+)?(?![\w.])
          | (?:{NUMBER}(?:\ ?(?:ns|us|µs|μs|ms|secs?|seconds?|mins?|minutes?|hrs?|hours?)|[smh]|\ s)\b\ ?)+
        )
      | (?P<rate>{NUMBER}\ ?(?:\w{{1,10}}/s(?:ec(?:ond)?)?|[KMG]?bps)\b)
      | (?P<size>{NUMBER}(?:\ ?(?:[KMGTkmgt]i?B|[Bb]ytes?|B)|[KMGT])\b)
      | (?P<address>\d{{1,3}}(?:\.\d{{1,3}}){{3}}(?::\d+)?\b)
    )
  | (?P<id>(?<!\w)(?:
        [0-9a-fA-F]{{8}}(?:-[0-9a-fA-F]{{4}}){{3}}-[0-9a-fA-F]{{12}}
      | 0x[0-9a-fA-F]+
      | sha\d+[:-][A-Za-z0-9+/=]+
      | (?:[0-9a-fA-F]{{2}}[:-]){{5}}[0-9a-fA-F]{{2}}
      | (?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{{7,}}
    )\b)
  | (?P<version>(?<![\w.])(?:v?\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z]+)*|v\d+(?:\.\d+)*)\b)
  | (?P<number>(?<![\w.])[-+]?{NUMBER}(?!\w))
  | (?P<word>{NAME_CHARACTER}*[^\W\d]{NAME_CHARACTER}*)
    """,
    re.VERBOSE,
)
WORD = re.compile(f"{NAME_CHARACTER}+")
NOT_A_QUANTITY = re.compile(r"(?i)(?:\b(?:pid|port|seed|id|line|job|process|thread)\W{0,3}|#|\w\[)$")
CODE = re.compile(r"^[A-Z]{1,8}-?\d{2,5}:?$")
FILE_NAME = re.compile(r"^[\w@+~-](?:[\w@.+~-]+\.[A-Za-z]\w{0,9}|\.[A-Za-z]\w{1,9})$")  # a.py, but not e.g.
LINE_NUMBER = re.compile(r"(?::\d+){1,2}$")
BUILD_HASH = re.compile(  # index-DiwrgTda.js, main.3f2a9c1be0.css
    r"(?<=[-._])(?:(?=[\w-]*(?:\d|[a-z][A-Z]))[\w-]{8}|(?=[a-zA-Z]*\d)[a-zA-Z0-9]{8,})(?=\.\w+(?:\.map)?$)"
)
QUOTED = re.compile(r"(?<![\w=])(?:\"[^\"]{1,200}\"|'[^']{1,200}'|`[^`]{1,200}`|‘[^’]{1,200}’|“[^”]{1,200}”)(?!\w)")
DIGIT_BESIDE_LETTER = re.compile(r"(?=\d[^\W\d_]|[^\W\d_]\d)")
RULER = re.compile(r"([^\w\s])\1{3,}")
LIST_OF_NAMES = re.compile(r"<path>(?:,? <path>)+")  # "ld a.o b.o c.o" is the same line when d.o is added
PROGRESS = re.compile(r"\[ *\d{1,3}%\]")  # pytest, CMake and others: how far along, not a result
SLOT = re.compile(r"<(n|size)>")
ALARM = re.compile(
    r"(?i)\b(?:err(?:or)?s?|fail\w*|fatal|warn\w*|exception|traceback|denied|refused|reject\w*|time[d ]*out|deprecated"
    r"|missing|not found|no such|cannot|can't|could not|couldn't|unable|invalid|corrupt\w*|panic\w*|segfault"
    r"|killed|abort\w*|skipp\w*|unreachable|retry\w*|conflict\w*|expired|unauthori[sz]ed|forbidden)\b"
)
BYTES = {"k": 1e3, "m": 1e6, "g": 1e9, "t": 1e12}


def _to_bytes(text):
    digits = re.match(NUMBER, text).group()
    unit = text[len(digits):].strip().lower()
    scale = BYTES.get(unit[:1], 1) if unit not in ("b", "byte", "bytes") else 1
    if "i" in unit:
        scale = 1024 ** ("kmgt".index(unit[0]) + 1)
    return float(digits.replace(",", "")) * scale


def _looks_random(word):
    if len(word) < 16:
        return False
    return len(DIGIT_BESIDE_LETTER.findall(word)) >= 4


@lru_cache(4096)
def _tidy_word(word):
    """Take line numbers, long digit runs and build hashes out of a name."""
    if CODE.match(word):  # TS2304, E0425: the number is the message
        return word
    if _looks_random(word) and "/" not in word and "\\" not in word:
        return "<id>"
    word = LINE_NUMBER.sub(":#", word)
    parts = re.split(r"([/\\])", word)
    parts = [BUILD_HASH.sub("#", part) for part in parts]
    parts = ["#" if _looks_random(part) else part for part in parts]
    return re.sub(r"\d{4,}", "#", "".join(parts))


def _flatten_json(line):
    try:
        data = json.loads(line)
    except ValueError:
        return line
    if not isinstance(data, dict):
        return line
    return " ".join(
        f"{key}={value if isinstance(value, str) else json.dumps(value)}"
        for key, value in data.items()
        if key.lower() not in ("ts", "time", "timestamp", "@timestamp")
    )


def clean(line):
    """What a person would see: no colour codes, and only the last state of a progress line."""
    if "\x1b" in line:
        line = ANSI.sub("", line)
    line = next((part for part in reversed(line.split("\r")) if part.strip()), "")
    line = CONTROL.sub("", line).strip()[: 25 * LINE_LIMIT]
    lower = line.lower()
    if any(hint in lower for hint in SECRET_HINTS):
        line = SECRET.sub(lambda m: m[1] + "<secret>", SECRET_KEY.sub("<secret>", line))
    return line


def read_line(line):
    """Turn a cleaned line into (literal, numbers). Returns None if it says nothing."""
    if line.startswith("{") and line.endswith("}"):
        line = _flatten_json(line)
    line = PROGRESS.sub("[%]", line[:LINE_LIMIT])
    numbers = []

    def replace(match):
        kind, text = match.lastgroup, match.group()
        if kind == "plain":
            return text
        if kind in ("number", "size") and len(text) > 24:
            return "<id>"
        if kind == "word":
            return _tidy_word(text)
        if kind == "url":
            return _tidy_word(text.split("?")[0].split("#")[0])
        if kind == "size":
            numbers.append(_to_bytes(text))
            return "<size>"
        if kind == "number":
            if NOT_A_QUANTITY.search(line, max(0, match.start() - 12), match.start()):
                return "<id>"
            numbers.append(float(text.replace(",", "")))
            return "<n>"
        kind = {"date": "time", "address": "id"}.get(kind, kind)
        return f"<{kind}>" + (" " if text.endswith(" ") else "")

    literal = CHANGING.sub(replace, line)
    literal = tidy(literal)
    if not any(c.isalnum() for c in literal):
        return None
    return literal, numbers


def shape_of(literal):
    """Take names out of a literal: paths, file names, quoted text and digits inside words."""

    def replace(match):
        word = match.group()
        core = word.rstrip(":.!?")
        if ("/" in core or "\\" in core) and len(core) > 1 or FILE_NAME.match(core):
            return "<path>" + word[len(core):]
        if CODE.match(word):
            return word
        return re.sub(r"\d+", "#", word)

    shape = LIST_OF_NAMES.sub("<path>", WORD.sub(replace, literal))
    return shape if shape.startswith("{") else QUOTED.sub("<q>", shape)  # in JSON, everything is quoted


class Output:
    """Collects the lines of one run."""

    def __init__(self):
        self.total = 0
        self.lines = {}  # literal -> [count, numbers or None], in order of appearance
        self.examples = {}  # literal -> the first real line that looked like this
        self._lock = threading.Lock()

    def add(self, raw):
        line = clean(raw)
        found = line and read_line(line)
        with self._lock:
            self.total += 1
            if not found:
                return
            literal, numbers = found
            if len(self.lines) >= MAX_LITERALS and literal not in self.lines:
                literal = shape_of(literal)
            if literal in self.lines:
                self.lines[literal][0] += 1
                self.lines[literal][1] = None
            else:
                self.lines[literal] = [1, numbers]
                self.examples[literal] = line[:LINE_LIMIT]


# ---------------------------------------------------------------------------
# Judging a run
# ---------------------------------------------------------------------------


def is_odd(value, seen):
    """Is this number clearly outside what earlier runs showed?"""
    low, high = min(seen), max(seen)
    if low <= value <= high:
        return False
    if low == high == 0 or (value == 0 and low > 0):
        return True  # "0 errors" became 3, or "214 tests" became 0
    if value > high and all(a < b for a, b in zip(seen, seen[1:])):
        return False  # a counter that always goes up
    slack = max(high - low, 0.2 * max(abs(low), abs(high)), 1)
    floor, ceiling = low - slack, high + slack
    if low > 0:  # a number that varies by a factor is judged by that factor
        floor = max(floor, low * low / high / 2)
        if high > 5 * low:
            ceiling = high * high / low
    return value < floor or value > ceiling


class Families:
    """Groups shapes that differ in one word, if that word is known to vary.

    "Building api", "Building web" and "Building docs" teach that the second word
    varies, so "Building admin" is not news. "Upload done" becoming "Upload failed"
    is, because that word never varied before.
    """

    def __init__(self, literals):
        shapes = {literal: shape_of(literal) for literal in literals}
        self._parent = {}
        slots = {}
        for shape in dict.fromkeys(shapes.values()):  # oldest first, so that a family keeps its name
            self._parent[shape] = shape
            for key, _ in self._keys(shape):
                slots.setdefault(key, []).append(shape)
        self._slots = {key: group[0] for key, group in slots.items() if len(group) >= 3}
        for key, first in self._slots.items():
            for shape in slots[key]:
                self._parent[self._root(shape)] = self._root(first)
        self._of = {literal: self._root(shape) for literal, shape in shapes.items()}

    @staticmethod
    def _keys(shape):
        words = shape.split(" ")
        if 2 <= len(words) <= 40:
            for i, word in enumerate(words):
                yield " ".join(words[:i] + ["\0"] + words[i + 1:]), word

    def _root(self, shape):
        while self._parent[shape] != shape:
            self._parent[shape] = shape = self._parent[self._parent[shape]]
        return shape

    def of(self, literal):
        if literal not in self._of:
            self._of[literal] = self._find(shape_of(literal))
        return self._of[literal]

    def _find(self, shape):
        if shape in self._parent:
            return self._root(shape)
        for key, word in self._keys(shape):
            if key in self._slots and not ALARM.search(word):
                return self._root(self._slots[key])
        return shape


def judge(run, past, failed=False, examples=None):
    """Compare a run with earlier good runs. Returns a list of findings.

    A finding is {kind, keys, text, detail}. A key names what was unusual, so a run
    that was reported for it is left out when deciding what is usual for that key,
    until it has been reported ADOPT_AFTER times. The examples show what a literal
    really looked like.
    """
    examples = {**(examples or {}), **run.get("examples", {})}
    if not past or (len(past) < LEARN_RUNS and not failed):
        return []

    reported = Counter(key for p in past for key in p["flags"])

    def usual_runs(key):
        if 0 < reported[key] < ADOPT_AFTER:
            return [i for i, p in enumerate(past) if key not in p["flags"]]
        return range(len(past))

    if not run["lines"] and all(p["lines"] for p in past):
        if len(usual_runs("empty")) and reported["empty"] < ADOPT_AFTER:
            usual = describe_range([p["total"] for p in past], "n")
            return [finding("missing", "empty", "It printed nothing.", f"usually {usual} lines")]

    known = dict.fromkeys(literal for p in past for literal in p["lines"])
    families = Families(known)
    past_families = [_by_family(p, families) for p in past]
    now = _by_family(run, families)

    # Lines of a kind that no earlier run printed.
    new = {}
    for family, literals in now.items():
        key = "new|" + family
        if not any(family in past_families[i] for i in usual_runs(key)):
            text = examples.get(literals[0], literals[0])
            count = sum(run["lines"][x][0] for x in literals)
            before = reported[key]
            detail = f"{count} lines like this" if count > 1 else ""
            if before:
                detail = _join(detail, f"also in {before} earlier run{'s' * (before > 1)}")
            new[literals[0]] = finding("new", key, text, detail)

    # Lines that every earlier run printed. A line missing from the last ADOPT_AFTER
    # runs is no longer expected, so only those runs are searched.
    recent = dict.fromkeys(literal for p in reversed(past[-ADOPT_AFTER:]) for literal in p["lines"])
    gone, fewer = {}, {}
    for literal in recent:
        family = families.of(literal)
        if family not in now:
            key = "gone|" + family
            if family not in gone and all(family in past_families[i] for i in usual_runs(key)):
                gone[family] = next(p[family] for p in reversed(past_families) if family in p)
        elif literal not in run["lines"]:
            if all(literal in past[i]["lines"] for i in usual_runs("fewer|" + family)):
                fewer.setdefault(family, []).append(literal)

    def missing(kind, family, literals):
        detail = f"and {len(literals) - 1} more like it" if len(literals) > 1 else ""
        return finding("missing", f"{kind}|{family}", examples.get(literals[0], literals[0]), detail)

    gone = {literals[0]: missing("gone", family, literals) for family, literals in gone.items()}
    found = [*new.values(), *gone.values()] if failed else pair_up(new, gone)
    for family, literals in list(fewer.items()):
        # A renamed file is one line gone and one line new. Only count what was not replaced.
        if len(literals) > sum(literal not in known for literal in now[family]):
            found.append(missing("fewer", family, literals))
        else:
            del fewer[family]

    if failed:
        return found

    # Numbers.
    for literal, (count, numbers) in run["lines"].items():
        family = families.of(literal)
        for slot, value in enumerate(numbers or ()):
            key = f"number|{literal}|{slot}"
            seen = _series(past, usual_runs(key), lambda p, i: p["lines"].get(literal), slot)
            if len(seen) < LEARN_RUNS and len(now[family]) == 1:
                key = f"number|{family}|{slot}"
                seen = _series(past, usual_runs(key), lambda p, i: _only(p, past_families[i], family), slot)
            if len(seen) >= LEARN_RUNS and is_odd(value, seen):
                unit = SLOT.findall(literal)[slot]
                detail = f"{show_number(value, unit)}, usually {describe_range(seen, unit)}"
                found.append(finding("number", key, examples.get(literal, literal), detail))
                break

    # How many lines of one kind.
    for family, literals in now.items():
        key = "count|" + family
        seen = [sum(past[i]["lines"][x][0] for x in past_families[i].get(family, ())) for i in usual_runs(key)]
        count = sum(run["lines"][x][0] for x in literals)
        if family not in fewer and min(seen, default=0) > 0 and max(seen + [count]) >= 5:
            if is_odd(count, seen) and (count > 2 * max(seen) or count < min(seen) / 2):
                text = examples.get(literals[0], literals[0])
                detail = f"{count} lines like this, usually {describe_range(seen, 'n')}"
                found.append(finding("number", key, text, detail))

    # Time taken.
    seen = [past[i]["secs"] for i in usual_runs("time") if past[i]["secs"] is not None]
    if run["secs"] is not None and len(seen) >= LEARN_RUNS:
        low, high, secs = min(seen), max(seen), run["secs"]
        if secs > 3 * high and secs > high + 5 or secs < low / 4 and low > 4:
            detail = f"usually {show_time(low)} to {show_time(high)}"
            found.append(finding("time", "time", f"It took {show_time(secs)}.", detail))
    return found


def pair_up(new, gone):
    """A new line and a missing line that open with the same words are one line that changed."""

    def by_opening(literals):
        openings = {}
        for literal in literals:
            openings.setdefault(literal.split("<")[0], []).append(literal)
        return {o: found[0] for o, found in openings.items() if len(found) == 1 and re.search(r"\w{3}", o)}

    before, after = by_opening(gone), by_opening(new)
    for opening in before.keys() & after.keys():
        now, was = new[after[opening]], gone.pop(before[opening])
        now.update(kind="changed", keys=now["keys"] + was["keys"], detail=f"usually: {was['text']}")
    return [*new.values(), *gone.values()]


def finding(kind, key, text, detail):
    return {"kind": kind, "keys": [key], "text": text, "detail": detail}


def quiet_the_chatty(found, past):
    """Some commands print something new every time. For those, new lines are only
    reported when they sound like trouble. Returns (findings, how many were left out)."""
    history = [p["fresh"] for p in past if p.get("fresh") is not None]
    if len(history) < 3 or statistics.median(history) < 1:
        return found, 0
    kept = [f for f in found if f["kind"] != "new" or ALARM.search(f["text"])]
    return kept, len(found) - len(kept)


def _by_family(run, families):
    grouped = {}
    for literal in run["lines"]:
        grouped.setdefault(families.of(literal), []).append(literal)
    return grouped


def _only(run, grouped, family):
    literals = grouped.get(family, ())
    return run["lines"][literals[0]] if len(literals) == 1 else None


def _series(past, indexes, get, slot):
    values = []
    for i in indexes:
        entry = get(past[i], i)
        if entry and entry[1] and len(entry[1]) > slot:
            values.append(entry[1][slot])
    return values


def _join(*parts):
    return ", ".join(p for p in parts if p)


def show_number(value, unit="n"):
    if unit == "size":
        for name, scale in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
            if value >= scale:
                return f"{value / scale:.1f} {name}"
        return f"{value:.0f} bytes"
    return f"{value:.0f}" if value == int(value) else f"{value:g}"


def describe_range(seen, unit):
    low, high = show_number(min(seen), unit), show_number(max(seen), unit)
    return low if low == high else f"{low} to {high}"


def show_time(secs):
    if secs < 60:
        return f"{secs:.1f} s"
    minutes, secs = divmod(round(secs), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min {secs} s"


# ---------------------------------------------------------------------------
# Memory: one small file per command
# ---------------------------------------------------------------------------


def store_folder():
    if os.environ.get("ASUSUAL_HOME"):
        return Path(os.environ["ASUSUAL_HOME"])
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "asusual"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "asusual"


class Memory:
    """What is known about one command."""

    def __init__(self, folder, title, where):
        self.title, self.where = clean(title), where
        digest = hashlib.sha256(f"{where}\0{title}".encode("utf-8", "surrogatepass")).hexdigest()[:16]
        self.path = folder / f"{digest}.json.gz"
        self.log = folder / f"{digest}.log"
        self.past, self.last, self.ok_codes = [], None, [0]
        self.examples = {}  # literal -> a real line that looked like this

    @classmethod
    def open(cls, path):
        data = cls._read(path)
        memory = cls(path.parent, data["title"], data["where"])
        memory.path, memory.log = path, path.with_name(path.name.replace(".json.gz", ".log"))
        memory._fill(data)
        return memory

    @staticmethod
    def _read(path):
        with gzip.open(path, "rt", encoding="utf-8") as file:
            return json.load(file)

    def _fill(self, data):
        texts = data["texts"]
        self.ok_codes, self.last = data["ok_codes"], data["last"]
        self.past = data["past"]
        self.examples = {texts[i]: line for i, line in data["examples"]}
        for run in filter(None, [*self.past, self.last]):
            run["lines"] = {texts[i]: [count, numbers] for i, count, numbers in run["lines"]}

    def load(self):
        if not self.path.exists():
            return
        try:
            self._fill(self._read(self.path))
        except (OSError, EOFError, ValueError, KeyError, TypeError, IndexError):
            damaged = self.path.with_suffix(".damaged")
            os.replace(self.path, damaged)
            say(f"asusual: the history of this command was damaged. Starting again. The old file is {damaged}")

    def save(self):
        texts = {}

        def pack(run):
            lines = [[texts.setdefault(x, len(texts)), count, numbers] for x, (count, numbers) in run["lines"].items()]
            return {**run, "lines": lines}

        data = {
            "title": self.title,
            "where": self.where,
            "ok_codes": self.ok_codes,
            "past": [pack(p) for p in self.past],
            "last": self.last and pack(self.last),
        }
        data["examples"] = [[texts[x], line] for x, line in self.examples.items() if x in texts and x != line]
        data["texts"] = list(texts)
        part = self.path.with_suffix(".part")
        with gzip.open(part, "wt", encoding="utf-8", compresslevel=3) as file:
            json.dump(data, file, ensure_ascii=False, separators=(",", ":"))
        os.replace(part, self.path)

    @contextmanager
    def locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = self.path.with_suffix(".lock")
        deadline = time.monotonic() + 10
        while True:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
                break
            except (FileExistsError, PermissionError):
                if time.monotonic() > deadline:  # left behind by a run that was killed
                    break
                time.sleep(0.02)
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)


def all_memories(folder):
    memories = []
    for path in sorted(folder.glob("*.json.gz"), key=lambda p: -p.stat().st_mtime):
        try:
            memories.append(Memory.open(path))
        except (OSError, EOFError, ValueError, KeyError, TypeError, IndexError):
            say(f"asusual: skipped a damaged file: {path}")
    return memories


# ---------------------------------------------------------------------------
# Running the command
# ---------------------------------------------------------------------------


def decode(line):
    try:
        return line.decode("utf-8")
    except UnicodeDecodeError:
        return line.decode("oem" if os.name == "nt" else "latin-1", "replace")


def pump(source, sink, output, log):
    """Copy bytes to the screen as they come, and collect the lines."""
    rest = b""
    while True:
        chunk = os.read(source, 65536)
        if not chunk:
            break
        left = chunk if sink else b""
        while left:
            try:
                left = left[os.write(sink, left):]
            except OSError:  # the reader went away, as in "asusual cmd | head"
                sink = left = None
        if log:
            log.write(chunk)
        *lines, rest = (rest + chunk).split(b"\n")
        for line in lines:
            output.add(decode(line))
    if rest:
        output.add(decode(rest))


def run_command(command, quiet, output, log):
    """Run the command. Returns its exit code, or None if it was interrupted."""
    env = dict(os.environ, PYTHONUNBUFFERED=os.environ.get("PYTHONUNBUFFERED", "1"))
    on_screen = sys.stdout.isatty() and sys.stderr.isatty()
    if on_screen and not quiet and "NO_COLOR" not in env:
        for name, value in (("FORCE_COLOR", "1"), ("CLICOLOR_FORCE", "1"), ("CARGO_TERM_COLOR", "always")):
            env.setdefault(name, value)

    if len(command) == 1 and re.search(r"\s", command[0]) and not shutil.which(command[0]):
        args, shell = command[0], True  # asusual "make && make test"
    else:
        program = shutil.which(command[0])
        if not program:
            say(f"asusual: command not found, or not a program that can be run: {command[0]}")
            raise SystemExit(127)
        args, shell = [program, *command[1:]], False

    merge = quiet or on_screen  # one pipe keeps the order of output and errors
    try:
        process = subprocess.Popen(
            args, shell=shell, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge else subprocess.PIPE
        )
    except OSError as error:
        say(f"asusual: cannot run {command[0]}: {error.strerror}")
        raise SystemExit(126) from None

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: process.terminate())
    sinks = [(process.stdout, None if quiet else 1)]
    if not merge:
        sinks.append((process.stderr, 2))
    readers = [
        threading.Thread(target=pump, args=(pipe.fileno(), sink, output, log), daemon=True) for pipe, sink in sinks
    ]
    for reader in readers:
        reader.start()

    interrupted = False
    while True:
        try:
            code = process.wait()
            break
        except KeyboardInterrupt:  # Ctrl+C reaches the command too. Let it finish its own way.
            interrupted = True
    # A command may leave a background process that keeps the pipe open. Do not wait for that one.
    for reader in readers:
        seen = -1
        while reader.is_alive() and seen != output.total:
            seen = output.total
            reader.join(1)
    if interrupted:
        return None
    return 128 - code if code < 0 else code


# ---------------------------------------------------------------------------
# Telling the person
# ---------------------------------------------------------------------------

LABELS = {"new": ("NEW", "33"), "changed": ("CHANGED", "33"), "missing": ("MISSING", "31"), "number": ("NUMBER", "35"), "time": ("TIME", "36")}


def say(text=""):
    print(text, file=sys.stderr, flush=True)


def paint(text, code):
    if "NO_COLOR" in os.environ or not sys.stderr.isatty():
        return text
    return f"\x1b[{code}m{text}\x1b[0m"


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def tidy(text):
    """Shorten rulers and wide gaps: "===== 22 passed =====" fits on a line."""
    return " ".join(RULER.sub(r"\1\1\1", text).split())


def pick(found, limit):
    """The findings to show, in order. Lines that sound like trouble go first when there are too many."""
    if len(found) <= limit:
        return found
    ranked = sorted(range(len(found)), key=lambda i: (not ALARM.search(found[i]["text"]), i))
    return [found[i] for i in sorted(ranked[:limit])]


def show_findings(found, limit):
    for kind, (label, color) in LABELS.items():
        group = [f for f in found if f["kind"] == kind]
        shown = pick(group, limit)
        for f in shown:
            say(f"  {paint(f'{label:<8}', color)} {tidy(f['text'])}")
            if f["detail"]:
                say(f"           {paint(tidy(f['detail']), '2')}")
        if len(group) > len(shown):
            say(f"           {paint(f'... and {len(group) - len(shown)} more', '2')}")


def report(run, quiet=False):
    """Print the result of one run."""
    found, runs, left_out = run["found"], run["compared"], run["left_out"]
    compared = f"compared with {plural(runs, 'good run')}"
    if run["failed"]:
        head = f"asusual: failed with exit code {run['code']}"
        if not runs:
            return say(f"{head}. There is no good run to compare it with yet. If that code is fine, run: asusual --ok")
        new = [f for f in found if f["kind"] == "new"]
        missing = [f for f in found if f["kind"] == "missing"]
        if not found:
            return say(f"{head}, but the output looks as usual ({compared})")
        say()
        say(paint(f"{head} ({compared})", "1"))
        if new:
            say("\n  Not in any good run:")
            shown = pick(new, 40)
            for f in shown:
                say(f"    {f['text']}")
            if len(new) > len(shown):
                say(paint(f"    ... and {len(new) - len(shown)} more", "2"))
        if missing:
            more = f", and {len(missing) - 1} more" if len(missing) > 1 else ""
            say(f"\n  In every good run, but not here:\n    {missing[0]['text']}{more}")
        return None
    if not found:
        if not quiet:
            if runs < LEARN_RUNS:
                say(paint(f"asusual: learning, {runs + 1} of {LEARN_RUNS} good runs seen", "2"))
            else:
                extra = f", {plural(left_out, 'new line')} as this command often has" if left_out else ""
                say(paint(f"asusual: as usual ({compared}{extra})", "2"))
        return None
    say()
    were = "thing was" if len(found) == 1 else "things were"
    say(paint(f"asusual: {len(found)} {were} not as usual ({compared})", "1"))
    say()
    show_findings(found, 10)
    say()
    return say(paint("  If this is fine, run: asusual --ok", "2"))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def settle(memory, output, code, secs):
    """Judge a run and remember it. Returns the run with its findings."""
    run = {"at": round(time.time()), "code": code, "secs": secs, "total": output.total, "lines": output.lines}
    run["failed"] = code not in memory.ok_codes
    run["compared"], run["left_out"] = len(memory.past), 0
    found = judge({**run, "examples": output.examples}, memory.past, run["failed"], memory.examples)
    memory.examples = {**output.examples, **memory.examples}
    if not run["failed"] and len(memory.past) >= LEARN_RUNS:
        run["fresh"] = sum(f["kind"] in ("new", "changed") for f in found)
        found, run["left_out"] = quiet_the_chatty(found, memory.past)
    run["flags"] = [key for f in found for key in f["keys"]]
    if not run["failed"]:
        kept = {key: run[key] for key in ("at", "code", "secs", "total", "lines", "flags")}
        memory.past = [*memory.past, {**kept, "fresh": run.get("fresh")}][-KEEP_RUNS:]
    run["found"] = found
    memory.last = run if run["failed"] else {**run, "lines": {}}
    return run


def accept(memory):
    """Count what was reported about the last run as usual from now on."""
    last = memory.last
    flags = set(last["flags"])
    for run in memory.past:
        run["flags"] = [key for key in run["flags"] if key not in flags]
    if last["failed"]:
        memory.ok_codes.append(last["code"])
        memory.past = [*memory.past, {**last, "flags": []}][-KEEP_RUNS:]
        say(f"asusual: exit code {last['code']} and this output now count as usual for: {memory.title}")
    elif flags:
        say(f"asusual: {plural(len(flags), 'change')} now count{'s' * (len(flags) == 1)} as usual for: {memory.title}")
    else:
        say(f"asusual: nothing to accept. The last run was as usual: {memory.title}")
    last.update(flags=[], found=[], failed=False, lines={})


def find_memory(folder, title, where):
    """The memory of a named command, or of the last command run in this folder."""
    if title:
        memory = Memory(folder, title, where)
        memory.load()
    else:
        memory = next((m for m in all_memories(folder) if m.where in ("", str(Path.cwd()))), None)
    if not memory or not memory.last:
        say(f"asusual: nothing is known about {title or 'any command run in this folder'}")
        raise SystemExit(1)
    return memory


def show_known(memories):
    for m in memories:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(m.last["at"]))
        state = "failed" if m.last["failed"] else plural(len(m.last["found"]), "finding") if m.last["found"] else "as usual"
        print(f"{when}  {plural(len(m.past), 'good run'):<12}  {state:<11}  {m.title}" + (f"  ({m.where})" if m.where else ""))


def as_json(run, memory):
    return json.dumps(
        {
            "command": memory.title,
            "exit_code": run["code"],
            "failed": run["failed"],
            "learning": run["compared"] < LEARN_RUNS,
            "as_usual": not run["failed"] and not run["found"],
            "compared_with": run["compared"],
            "seconds": run["secs"],
            "findings": [{key: f[key] for key in ("kind", "text", "detail")} for f in run["found"]],
            "output_file": str(memory.log),
        },
        ensure_ascii=True,
        indent=2,
    )


def parse(argv):
    parser = argparse.ArgumentParser(
        prog="asusual",
        usage="asusual [options] command [arguments]\n       command | asusual --name NAME [options]",
        description="Run a command, and hear when something about it was not as usual.",
        allow_abbrev=False,
    )
    add = parser.add_argument
    add("-q", "--quiet", action="store_true", help="hide the output, and print only what was not as usual")
    add("-s", "--strict", action="store_true", help=f"exit with {STRICT_EXIT} if a successful run was not as usual")
    add("-n", "--name", help="remember under this name, in any folder. Needed when reading from a pipe")
    add("--json", action="store_true", help="hide the output, and print the result as JSON")
    add("--ok", action="store_true", help="count what was reported last time as usual")
    add("--show", action="store_true", help="show the last report again")
    add("--list", action="store_true", help="list the commands that are remembered")
    add("--forget", action="store_true", help="forget a command")
    add("--version", action="version", version=f"asusual {__version__}")
    add("command", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if options.command[:1] == ["--"]:
        del options.command[0]
    managing = options.ok or options.show or options.list or options.forget
    if not options.command and not managing:
        if sys.stdin is None or sys.stdin.isatty():
            parser.print_help()
            raise SystemExit(2)
        if not options.name:
            parser.error("reading from a pipe needs --name, for example: cat build.log | asusual --name build")
    if options.forget and not (options.command or options.name):
        parser.error("--forget needs a command or --name")
    return options


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding=stream.encoding if stream.isatty() else "utf-8", errors="replace")
    options = parse(argv)
    command, folder = options.command, store_folder()
    title = options.name or (command[0] if len(command) == 1 else shlex.join(command))
    where = "" if options.name else str(Path.cwd())

    if options.list:
        show_known([m for m in all_memories(folder) if m.last])
        return 0
    if options.show:
        memory = find_memory(folder, title, where)
        show_known([memory])
        report(memory.last)
        return 0
    if options.ok or options.forget:
        memory = find_memory(folder, title, where)
        with memory.locked():
            if options.ok:
                accept(memory)
                memory.save()
            else:
                memory.path.unlink()
                memory.log.unlink(missing_ok=True)
                say(f"asusual: forgot {memory.title}")
        return 0

    quiet = options.quiet or options.json
    memory, output, log = Memory(folder, title, where), Output(), None
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        log = open(memory.log, "wb") if quiet else None
    except OSError as error:
        say(f"asusual: cannot write to {folder} ({error.strerror}), so this run will not be remembered")
        quiet = options.json

    started = time.monotonic()
    if command:
        code = run_command(command, quiet, output, log)
        secs = round(time.monotonic() - started, 2)
    else:
        pump(0, None if quiet else 1, output, log)
        code, secs = 0, None
    if log:
        log.close()
    if code is None:
        say("asusual: interrupted, so this run was not remembered")
        return 130

    try:
        with memory.locked():
            memory.load()
            run = settle(memory, output, code, secs)
            memory.save()
        if options.json:
            print(as_json(run, memory))
        else:
            report(run, quiet)
            if quiet and (run["failed"] or run["found"]):
                if run["failed"] and not any(f["kind"] == "new" for f in run["found"]):
                    say("\n  Last lines:")
                    for line in memory.log.read_bytes().splitlines()[-20:]:
                        say(f"    {clean(decode(line))}")
                say(paint(f"\n  Full output: {memory.log}", "2"))
    except Exception as error:  # a problem in here must never change what the command's caller sees
        say(f"asusual: could not judge this run ({type(error).__name__}: {error}). The command itself was not affected.")
        return code
    return STRICT_EXIT if options.strict and run["found"] and not run["failed"] else code


def entry():
    code = main()
    if threading.active_count() > 1:  # a background process still holds the pipe, and a normal exit would wait for it
        sys.stdout.flush()
        os._exit(code)
    sys.exit(code)


if __name__ == "__main__":
    entry()
