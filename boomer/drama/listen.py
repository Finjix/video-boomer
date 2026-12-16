"""Review by ear and eye on any agent host: local ASR for the sound, plain image files for the picture.

The reviewer cannot hear, so `listen` transcribes each take blind with Qwen3-ASR (boomer.drama.asr) and prints what
was said, when, at what pitch, and where it differs from the script. The reviewer judges and records the result with
`note`. Words over silence or wind (no voiced energy, no pitch) are flagged: ASR can invent them. Pitch is a hint for a
line in the wrong voice; emotion, lip sync and the music balance still come from the sheets and the numbers.

Reference images are opened with the host's own image viewer; `refs` lists them and remembers which bytes were listed,
and `note_refs` records the reviewer's observation against exactly those bytes (review/references.json).
"""
from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path

from boomer.drama import asr, creative, dialogue, edit, media, render
from boomer.drama.project import Project, read, write

GAP = 0.2               # a pause longer than this between characters starts a new phrase (the aligner's step is
                        # 0.08 s; quick turns between speakers leave about 0.24 s)
EDGE = 0.05             # a word this close to a final-cut slice's edge may be clipped or belong to the next shot
REFERENCE_QUESTION = "人和物比例是否真实协调，表情、姿态和遮挡是否自然"


# ---------------------------------------------------------------- hearing

def phrases(chars: list[dict], gap: float = GAP) -> list[dict]:
    out = []
    for c in chars:
        if out and c["start"] - out[-1]["end"] <= gap:
            out[-1]["text"] += c["text"] if _cjk(c["text"]) or _cjk(out[-1]["text"][-1]) else " " + c["text"]
            out[-1]["end"] = c["end"]
        else:
            out.append(dict(c))
    return out


def _cjk(text: str) -> bool:
    return bool(text) and ord(text[0]) > 0x2E7F


def _pitch(wav: Path):
    """Pitch track of a WAV: (times, f0 with NaN where unvoiced), or None without librosa."""
    try:
        import librosa
        import numpy as np
    except ImportError:
        return None
    audio, rate = asr._read(wav)
    if len(audio) < rate * 0.2:
        return None
    f0, _, _ = librosa.pyin(audio, fmin=70, fmax=1000, sr=rate, frame_length=2048)
    return librosa.times_like(f0, sr=rate, hop_length=512), np.asarray(f0)


def _judge(found: list[dict], levels: list[float], track) -> list[dict]:
    """Median pitch of each phrase, and whether it looks like ASR made it up: no voiced energy and no pitch. Under a
    music bed real speech can miss the energy threshold, so energy alone never flags it."""
    for ph in found:
        a, b = ph["start"] - 0.05, ph["end"] + 0.05
        loud = media.voiced(levels, max(0.0, a), b) if levels else True
        hz, voiced = None, None
        if track is not None:
            import numpy as np
            times, f0 = track
            part = f0[(times >= a) & (times <= b)]
            if len(part):
                voiced = float(np.mean(~np.isnan(part)))
                if voiced > 0:
                    hz = round(float(np.nanmedian(part)))
        ph["pitch"] = hz
        ph["suspect"] = not loud and (voiced is None or voiced < 0.15)
    return found


def hear(wavs: list[Path]) -> list[dict]:
    """Blind transcripts of WAVs: {"text", "chars", "phrases"} each."""
    results = asr.transcribe(wavs)
    for wav, r in zip(wavs, results):
        r["phrases"] = _judge(phrases(r["chars"]), media.energy(wav), _pitch(wav) if r["chars"] else None)
    return results


def differences(expected: str, heard: str) -> list[str]:
    """Where the heard words differ from the expected ones, character by character (punctuation ignored)."""
    a, b = creative.spoken(expected), creative.spoken(heard)
    out = []
    for op, i, j, k, m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "replace":
            out.append(f"「{a[i:j]}」听成「{b[k:m]}」")
        elif op == "delete":
            out.append(f"缺「{a[i:j]}」")
        elif op == "insert":
            out.append(f"多「{b[k:m]}」")
    return out


def _phrase_line(ph: dict, offset: float = 0.0) -> str:
    extra = [f"{ph['pitch']}Hz"] if ph.get("pitch") else []
    extra += ["疑似幻听：无人声能量"] if ph.get("suspect") else []
    return f"    [{ph['start'] + offset:.2f}–{ph['end'] + offset:.2f}] {ph['text']}" + (f"  ({'，'.join(extra)})" if extra else "")


def _asr_file(p: Project, sid: str) -> Path:
    return p.path("clips", f"{sid}.asr.json")


def clips(p: Project, ids: list[str] | None = None, force: bool = False) -> list[dict]:
    """Transcribe the takes (all that exist, or `ids`) and print each beside its script. Results are kept per take
    in clips/<shot>.asr.json and reused until the clip changes or `force`."""
    shots = {x["id"]: x for x in p.script()["shots"]}
    unknown = [i for i in ids or [] if i not in shots]
    if unknown:
        raise ValueError(f"unknown shots: {', '.join(unknown)}")
    ids = ids or [i for i in shots if p.path("clips", f"{i}.mp4").exists()]
    takes, todo = {}, []
    for sid in ids:
        if not p.path("clips", f"{sid}.mp4").exists():
            raise FileNotFoundError(f"{sid}: no clip yet")
        qa = dialogue.prepare(p, shots[sid])
        old = read(_asr_file(p, sid), {})
        if old.get("source") == qa["source"] and not force:
            takes[sid] = qa, old
        elif not qa.get("audio") or qa.get("silent"):
            nothing = {"source": qa["source"], "text": "", "chars": [], "phrases": []}
            write(_asr_file(p, sid), nothing)
            takes[sid] = qa, nothing
        else:
            todo.append((sid, qa))
    for (sid, qa), heard in zip(todo, hear([p.path(qa["audio"]) for _, qa in todo]) if todo else []):
        write(_asr_file(p, sid), dict(source=qa["source"], **heard))
        takes[sid] = qa, heard
    out = []
    for sid in ids:
        qa, heard = takes[sid]
        out.append(_report_clip(p, shots[sid], qa, heard))
    return out


def _report_clip(p: Project, shot: dict, qa: dict, heard: dict) -> dict:
    sid = shot["id"]
    script = "".join(d["line"] for d in shot.get("dialogue", []))
    rows = [f"{sid} · {qa['clip_seconds']:.2f}s · {dialogue.status(qa)} · 看图 {p.path(qa['sheet'])}"]
    if not qa.get("audio"):
        rows.append("    无音轨")
    elif qa.get("silent"):
        rows.append("    近静音")
    rows.append("  听到：" + ("" if heard["phrases"] else "（没有识别出人声）"))
    rows += [_phrase_line(ph) for ph in heard["phrases"]]
    if shot.get("dialogue"):
        rows.append("  脚本：" + " / ".join(f"{d.get('speaker') or d.get('who')}「{d['line']}」"
                                          for d in shot["dialogue"]))
    if qa.get("lines") is not None:
        rows.append("  已记录：" + (" / ".join(f"{l['text']} {l['start']:.2f}–{l['end']:.2f}" for l in qa["lines"])
                                   or "无对白"))
    diff = differences(script, "".join(ph["text"] for ph in heard["phrases"]))   # suspects too: the reviewer judges
    if script or heard["phrases"]:
        rows.append("  对照：" + ("与脚本逐字一致" if not diff else "；".join(diff)))
    print("\n".join(rows), flush=True)
    return {"id": sid, "status": dialogue.status(qa), "heard": heard["phrases"], "differences": diff}


def sample(p: Project) -> dict:
    wav = p.path("analysis", "sample_audio.wav")
    if not wav.exists():
        print("样片无音轨（或尚未 analyze）")
        return {}
    heard = hear([wav])[0]
    write(p.path("analysis", "sample_asr.json"), heard)
    print("样片 听到：\n" + "\n".join(_phrase_line(ph) for ph in heard["phrases"]), flush=True)
    return heard


def span(p: Project, start: float, end: float, source: str = "final") -> dict:
    """Transcribe [start, end] seconds of the final mix, the sample (`sample`) or a shot's take (its id)."""
    wav = (p.path("review", "final_audio", "mix.wav") if source == "final"
           else p.path("analysis", "sample_audio.wav") if source == "sample"
           else p.path("clips", f"{source}.audio.wav"))
    if not wav.exists():
        raise FileNotFoundError(f"{wav} missing (no soundtrack, or run final / analyze / qa first)")
    if not 0 <= start < end:
        raise ValueError("range must be 0 <= start < end")
    piece = p.path("review", "range.wav")
    piece.parent.mkdir(parents=True, exist_ok=True)
    media.audio_slices(wav, [(piece, start, end)])
    heard = hear([piece])[0]
    print(f"{source} {start:.2f}–{end:.2f}s 听到：\n" + ("\n".join(_phrase_line(ph, start) for ph in heard["phrases"])
                                                      or "    （没有识别出人声）"), flush=True)
    return heard


def final(p: Project, ids: list[str] | None = None) -> list[dict]:
    """Each shot's slice of the exported mix, heard blind, beside its subtitles. Flags words at a slice edge."""
    audio = read(p.path("review", "final_review.json"))["audio"]
    shots = [s for s in audio["shots"] if not ids or s["id"] in ids or s["id"].split(".")[0] in ids]
    if ids and not shots:
        raise ValueError(f"no final-cut audio for {', '.join(ids)}")
    edl = read(p.path("edl.json"))
    subs = edit.subtitle_events(edl)
    heard = hear([Path(s["audio"]) for s in shots])
    write(p.path("review", "final_asr.json"), {s["id"]: h for s, h in zip(shots, heard)})
    out = []
    for s, h in zip(shots, heard):
        length = s["end"] - s["start"]
        texts = [text for a, b, text in subs if s["start"] <= a < s["end"]]
        real = [ph for ph in h["phrases"] if not ph["suspect"]]
        flags = []
        if real and real[0]["start"] < EDGE and s["start"] > 0.1:
            flags.append("开头就有人声：可能是上一镜的尾音，或首字被切")
        if real and real[-1]["end"] > length - EDGE:
            flags.append("人声到切点还没停：尾字可能被切或拖进下一镜，用 --range 跨切点听")
        diff = differences("".join(texts), "".join(ph["text"] for ph in h["phrases"]))
        rows = [f"{s['id']} · {s['start']:.2f}–{s['end']:.2f}s", "  听到：" + ("" if h["phrases"] else "（没有识别出人声）")]
        rows += [_phrase_line(ph, s["start"]) for ph in h["phrases"]]
        rows.append("  字幕：" + (" / ".join(texts) or "无"))
        if texts or real:
            rows.append("  对照：" + ("与字幕逐字一致" if not diff else "；".join(diff)))
        rows += [f"  注意：{f}" for f in flags]
        print("\n".join(rows), flush=True)
        out.append({"id": s["id"], "heard": h["phrases"], "subtitles": texts, "differences": diff, "flags": flags})
    return out


# ---------------------------------------------------------------- recording what was heard

def read_observations(text_or_file: str) -> dict:
    path = Path(text_or_file)
    raw = path.read_text(encoding="utf-8-sig") if len(text_or_file) < 260 and path.is_file() else text_or_file
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("observations must be a JSON object keyed by shot id or image path")
    return value


def align_lines(script_lines: list[str], chars: list[dict]) -> list[tuple[float, float]]:
    """Each scripted line's (start, end) from the ASR character times, matching the texts character by character."""
    heard, times = [], []
    for c in chars:
        for ch in creative.spoken(c["text"]):
            heard.append(ch)
            times.append((c["start"], c["end"]))
    owner = [k for k, line in enumerate(script_lines) for _ in creative.spoken(line)]
    script = "".join(creative.spoken(line) for line in script_lines)
    found: dict[int, list[int]] = {}
    for block in difflib.SequenceMatcher(None, script, "".join(heard), autojunk=False).get_matching_blocks():
        for n in range(block.size):
            found.setdefault(owner[block.a + n], []).append(block.b + n)
    spans = []
    for k, line in enumerate(script_lines):
        hits = found.get(k)
        if not hits:
            raise ValueError(f"第 {k + 1} 句「{line}」在识别结果里找不到，请用 lines 或 times 写明时间")
        spans.append((times[min(hits)][0], times[max(hits)][1]))
    return spans


def note(p: Project, observations: dict) -> None:
    """Record verdicts in clips/<shot>.qa.json. Per shot: true / false (matches the script or not), or an object with
    matches_script, audio_issues and the line timing as one of
      "lines": [{"text", "start", "end"}, ...]   what was actually said ([] = no dialogue)
      "lines": "asr"                              the heard phrases as they are
      "times": [[start, end], ...] or "asr"       the scripted lines at these times / at the heard times
    A take with sound must have been heard (`listen`) in its current version."""
    shots = {x["id"]: x for x in p.script()["shots"]}
    for sid, obs in observations.items():
        if sid not in shots:
            raise ValueError(f"unknown shot {sid}")
        file = p.path("clips", f"{sid}.qa.json")
        qa = read(file, {})
        if not qa:
            raise FileNotFoundError(f"{sid}: no {file.name}; run qa or listen first")
        heard = read(_asr_file(p, sid), {})
        if qa.get("audio") and not qa.get("silent") and heard.get("source") != qa.get("source"):
            raise ValueError(f"{sid}: 这一版片段还没听过（或已换片），先运行 listen {p.name} --shots {sid}")
        update = {"matches_script": obs} if isinstance(obs, bool) else dict(obs)
        unknown = set(update) - {"matches_script", "lines", "audio_issues", "times"}
        if unknown:
            raise ValueError(f"{sid}: unknown fields {sorted(unknown)}")
        if update.get("lines") == "asr":
            update["lines"] = [{"text": ph["text"], "start": ph["start"], "end": ph["end"]}
                               for ph in heard.get("phrases", []) if not ph.get("suspect")]
        if "times" in update:
            times = update.pop("times")
            lines = shots[sid].get("dialogue", [])
            if times == "asr":
                times = align_lines([d["line"] for d in lines], heard.get("chars", []))
            if len(times) != len(lines):
                raise ValueError(f"{sid}: {len(lines)} scripted lines but {len(times)} times")
            update["lines"] = [{"who": d.get("speaker") or d.get("who"), "text": d["line"], "start": a, "end": b}
                               for d, (a, b) in zip(lines, times)]
        for line in update.get("lines") or []:
            if not (line.get("text") and 0 <= line["start"] < line["end"] <= qa["clip_seconds"] + 0.05):
                raise ValueError(f"{sid}: bad line {line}")
        if "audio_issues" in update and not isinstance(update["audio_issues"], list):
            raise ValueError(f"{sid}: audio_issues must be a list")
        qa.update(update)
        write(file, qa)
        print(f"{sid}: {dialogue.status(qa)}")


# ---------------------------------------------------------------- reference images

def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reference_files(p: Project) -> list[str]:
    """Every generated image a take can use: plates, masters, stage masters, keyframes, the cover and solo re-shoot openings."""
    s = p.script()
    names = [f"{folder}/{l['id']}.png" for l in s.get("locations", []) for folder in ("plates", "masters")]
    names += render.stage_files(s)
    names += [f"keyframes/{x['id']}.png" for x in s["shots"]] + ["cover.png"]
    names += [f"clips/{x['id']}.first.png" for x in s["shots"]]
    return [n for n in names if p.path(n).exists()]


def refs(p: Project, files: list[str] | None = None, everything: bool = False) -> list[Path]:
    """List the images to look at (by default those without a valid record) and remember their bytes."""
    notes = read(p.path("review", "references.json"), {})
    names = files or [n for n in reference_files(p)
                      if everything or notes.get(n, {}).get("sha256") != _digest(p.path(n))]
    shown = read(p.path("review", "references.shown.json"), {})
    out = []
    for name in names:
        path = p.path(name)
        if not path.exists():
            raise FileNotFoundError(path)
        shown[name] = _digest(path)
        status = "已记录" if notes.get(name, {}).get("sha256") == shown[name] else "待看"
        print(f"{status}  {name}  {path}")
        out.append(path)
    write(p.path("review", "references.shown.json"), shown)
    if names:
        print(f"逐张打开原图：{REFERENCE_QUESTION}。合格后用 note-refs 记录看到的具体依据。")
    else:
        print("参考图都已记录")
    return out


def note_refs(p: Project, observations: dict) -> None:
    """Record what was seen on each listed image ({"keyframes/S01.png": "依据", ...}; false removes a record)."""
    records = p.path("review", "references.json")
    notes = read(records, {})
    shown = read(p.path("review", "references.shown.json"), {})
    for name, text in observations.items():
        if text is False:
            notes.pop(name, None)
            continue
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{name} 请写明实际观察到的比例依据")
        path = p.path(name)
        sha = _digest(path) if path.exists() else None
        if not sha or shown.get(name) != sha:
            raise ValueError(f"{name} 未列出查看或已换图，请先运行 refs {p.name} {name} 并打开原图")
        notes[name] = {"sha256": sha, "note": text.strip()}
    write(records, notes)
    print(f"已记录 {len(observations)} 张")
