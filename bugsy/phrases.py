"""Incremental phrase selection for the Pocket Talker's decoded speech tokens."""

import re

PROTECTED = r"tool_call|tool_response|think"
PROTECTED_BLOCK = re.compile(r"<(" + PROTECTED + r")(?:\s[^>]*)?>.*?</\1>", re.I | re.S)
PROTECTED_OPEN = re.compile(r"<(?:" + PROTECTED + r")(?:\s[^>]*)?>", re.I)
MARKUP = re.compile(r"<[^>]{0,256}>")
OPEN_MARKUP = re.compile(r"<[^>]*$")
SENTENCE = re.compile(r"[.!?]+[”’\"')\]]*(?=\s)")
CLAUSE = re.compile(r"[,;:—](?=\s)")
ABBREVIATION = re.compile(
    r"\b(?:dr|mr|mrs|ms|prof|st|vs|etc|fig|no|approx|min|max|[a-z])\.$|\b(?:[a-z]\.){2,}$",
    re.IGNORECASE,
)
WORD_BREAK = re.compile(r"\s+")


class PhraseBuffer:
    def __init__(self, minimum, maximum, wait):
        self.minimum = minimum
        self.maximum = maximum
        self.wait = wait
        self.pending = ""
        self.since = None

    def append(self, delta, now):
        if delta:
            if self.since is None:
                self.since = now
            self.pending += delta

    def _split(self, text, final, expired):
        for boundary in SENTENCE.finditer(text[: self.maximum + 1] + (" " if expired else "")):
            prefix = text[:boundary.end()]
            if len(prefix.strip()) >= self.minimum and not ABBREVIATION.search(prefix):
                return boundary.end()
        if final and len(text) <= self.maximum:
            return len(text)
        for boundary in CLAUSE.finditer(text[: self.maximum + 1]):
            prefix = text[:boundary.end()]
            if len(prefix.strip()) >= self.minimum and (expired or len(prefix) >= self.maximum * .6):
                return boundary.end()
        if len(text) >= self.maximum or expired:
            breaks = [
                match.start() for match in WORD_BREAK.finditer(text)
                if self.minimum <= match.start() <= self.maximum
                and not ABBREVIATION.search(text[:match.start()])
            ]
            if breaks:
                return breaks[-1]
            if final:
                first_break = WORD_BREAK.search(text)
                return first_break.start() if first_break else len(text)
        return 0

    def take(self, now, final=False):
        raw = PROTECTED_BLOCK.sub("", self.pending).lstrip()
        unfinished = PROTECTED_OPEN.search(raw) or OPEN_MARKUP.search(raw)
        if unfinished:
            visible, tail = raw[:unfinished.start()], raw[unfinished.start():]
        else:
            visible, tail = raw, ""
        visible = MARKUP.sub("", visible)
        tail = "" if final else tail
        self.pending = visible + tail
        if not visible.strip():
            if not tail:
                self.pending, self.since = "", None
            return None
        expired = self.since is not None and now - self.since >= self.wait
        n = self._split(visible, final, expired)
        if not n:
            return None
        phrase = visible[:n].strip()
        self.pending = visible[n:].lstrip() + tail
        self.since = now if self.pending else None
        return phrase
