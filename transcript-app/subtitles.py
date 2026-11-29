MAX_CHARS_PER_CUE = 42
MAX_CUE_SECONDS = 5.0
MAX_GAP_SECONDS = 0.8
MIN_CUE_SECONDS = 0.2
SENTENCE_END = (".", "!", "?", "…")


def format_timestamp(seconds):
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, ms = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _should_break(current, word):
    previous = current[-1]
    if word["start"] - previous["end"] > MAX_GAP_SECONDS:
        return True
    if previous["word"].endswith(SENTENCE_END):
        return True
    if word["end"] - current[0]["start"] > MAX_CUE_SECONDS:
        return True
    text = " ".join(w["word"] for w in current) + " " + word["word"]
    return len(text) > MAX_CHARS_PER_CUE


def build_cues(words):
    groups = []
    current = []
    for word in words:
        if current and _should_break(current, word):
            groups.append(current)
            current = []
        current.append(word)
    if current:
        groups.append(current)

    cues = []
    for group in groups:
        start = group[0]["start"]
        end = max(group[-1]["end"], start + MIN_CUE_SECONDS)
        cues.append({
            "start": start,
            "end": end,
            "text": " ".join(w["word"] for w in group),
        })

    for cue, next_cue in zip(cues, cues[1:]):
        if cue["end"] > next_cue["start"]:
            cue["end"] = max(next_cue["start"], cue["start"] + 0.001)

    for index, cue in enumerate(cues, start=1):
        cue["index"] = index
        cue["start"] = round(cue["start"], 3)
        cue["end"] = round(cue["end"], 3)

    return cues


def to_srt(cues):
    blocks = [
        f"{cue['index']}\n"
        f"{format_timestamp(cue['start'])} --> {format_timestamp(cue['end'])}\n"
        f"{cue['text']}\n"
        for cue in cues
    ]
    return "\n".join(blocks)