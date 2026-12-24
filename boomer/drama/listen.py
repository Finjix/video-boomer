"""Review by ear and eye on any agent host: local ASR for the sound, plain image files for the picture.

The reviewer cannot hear, so `listen` transcribes each take blind with Qwen3-ASR (boomer.drama.asr) and prints what
was said, when, at what pitch, and where it differs from the script. The reviewer judges and records the result with
`note`. Words over silence or wind (no voiced energy, no pitch) are flagged: ASR can invent them. Pitch is a hint for a
line in the wrong voice; emotion, lip sync and the music balance still come from the sheets and the numbers.

`note` also records the picture verdict of a take (boomer.drama.look) next to what was heard.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path

from boomer.drama import asr, creative, dialogue, edit, look, media
from boomer.drama.project import Project, read, version, write

GAP = dialogue.GAP
EDGE = 0.05             # a word this close to a final-cut slice's edge may be clipped or belong to the next shot
PICTURE = {"picture_ok", "picture_issues", "seen", "scale", "touch"}
OFF_TIME = 0.5          # a recorded line this far from where it was heard is pointed out
PITCH_JUMP = 1.35       # a speaker this much higher or lower than in their other shots (three or more) is pointed out
align_lines = dialogue.align_lines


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
    everyone = {sid: takes[sid][1] if sid in takes else _heard_before(p, sid) for sid in shots}   # takes heard in earlier runs too
    table = voices(p.script(), everyone)
    if table:
        print("声线对照（只有一人说话的镜头，音高中位数；喊叫会高很多，听着不像同一个人才算问题）：\n"
              + "\n".join(f"  {line}" for line in table), flush=True)
    return out


def _heard_before(p: Project, sid: str) -> dict:
    """What was heard in the shot's current take in an earlier run ({} when it has none)."""
    clip = p.path("clips", f"{sid}.mp4")
    old = read(_asr_file(p, sid), {})
    return old if clip.exists() and old.get("source") == version(clip) else {}


def _voice(d: dict) -> str | None:
    """Who speaks a scripted line: the cast id, or an extra's `speaker` (None for an extra nobody named)."""
    return (d.get("speaker") or None) if d.get("who") == "extra" else d.get("who")


def voices(s: dict, heard: dict[str, dict]) -> list[str]:
    """Each speaker's pitch in the shots where only they speak, side by side: a voice that changes from shot to
    shot (a different actor's voice, or the wrong person speaking) shows as a jump, marked from three shots on.
    Extras are told apart by `speaker`; an unnamed extra gets no row (nothing says two of them are one person)."""
    names = {c["id"]: c.get("name") or c["id"] for c in s.get("cast", [])}
    rows: dict[str, list[tuple[str, float]]] = {}
    for x in s["shots"]:
        speakers = {_voice(d) for d in x.get("dialogue", [])}
        pitches = sorted(ph["pitch"] for ph in (heard.get(x["id"]) or {}).get("phrases", [])
                         if ph.get("pitch") and not ph.get("suspect"))
        if len(speakers) == 1 and None not in speakers and pitches:
            rows.setdefault(next(iter(speakers)), []).append((x["id"], pitches[len(pitches) // 2]))

    def cell(cells: list[tuple[str, float]], k: int) -> str:
        sid, hz = cells[k]
        others = sorted(v for n, (_, v) in enumerate(cells) if n != k)
        usual = others[len(others) // 2] if len(others) >= 2 else hz
        mark = "（偏高）" if hz > usual * PITCH_JUMP else "（偏低）" if hz * PITCH_JUMP < usual else ""
        return f"{sid} {hz:.0f}Hz{mark}"
    return [f"{names.get(who, who)}：" + " · ".join(cell(cells, k) for k in range(len(cells)))
            for who, cells in rows.items() if len(cells) > 1]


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
    """Each shot's slice of the exported mix, heard blind, beside its subtitles (from the EDL the MP4 was cut from,
    edit.exported). Flags words at a slice edge."""
    audio = read(p.path("review", "final_review.json"))["audio"]
    shots = [s for s in audio["shots"] if not ids or s["id"] in ids or s["id"].split(".")[0] in ids]
    if ids and not shots:
        raise ValueError(f"no final-cut audio for {', '.join(ids)}")
    subs = edit.subtitle_events(edit.exported(p))
    heard = hear([Path(s["audio"]) for s in shots])
    write(p.path("review", "final_asr.json"), {s["id"]: h for s, h in zip(shots, heard)})
    out = []
    for s, h in zip(shots, heard):
        length = s["end"] - s["start"]
        # the slice times are rounded to 0.1 ms; a subtitle starting on the slice's first frame is still its own
        texts = [text for a, b, text in subs if s["start"] - 1e-3 <= a < s["end"] - 1e-3]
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
        raise ValueError("observations must be a JSON object keyed by shot id")
    return value


def note(p: Project, observations: dict) -> None:
    """Record verdicts per shot. `true` means heard and seen: the lines match the script and the picture is right;
    `false` means the lines differ. An object takes
      matches_script, audio_issues and the line timing as one of
        "lines": [{"text", "start", "end"}, ...]   what was actually said ([] = no dialogue)
        "lines": "asr"                              the heard phrases as they are
        "times": [[start, end], ...] or "asr"       the scripted lines at these times / at the heard times
        "text_checked": true                        with lines whose words are neither the script's nor what was heard
      picture_ok (true / false), picture_issues (what is wrong in the picture; required with false) and
      seen (the cast ids counted in the picture; required to pass a shot of several people) and
      scale ({prop id: metres judged against the people in the picture, or null}; required to pass a shot of people
      with a prop that has a size, and the film's shots must agree) and
      touch (what people touch or stand against and which is in front, in words; required to pass a shot with people)
    in clips/<shot>.qa.json and clips/<shot>.look.json. A take must have been heard (`listen`, when it has sound)
    and shown by `look` (for picture fields) in its current version. `true` does not clear picture issues already
    recorded for the take: say {"picture_ok": true} for that. Every entry is checked before any is written."""
    shots = {x["id"]: x for x in p.script()["shots"]}
    checked = []
    for sid, obs in observations.items():
        if sid not in shots:
            raise ValueError(f"unknown shot {sid}")
        if not isinstance(obs, (bool, dict)):
            raise ValueError(f"{sid}: give true, false or an object")
        if obs is True and read(look.record_path(p, sid), {}).get("picture_issues"):
            raise ValueError(f"{sid}: 已记录画面问题 {read(look.record_path(p, sid))['picture_issues']}；"
                             f"确认画面没问题就写 {{\"picture_ok\": true}}")
        update = {"matches_script": obs, **({"picture_ok": True} if obs is True else {})} if isinstance(obs, bool) \
            else dict(obs)
        unknown = set(update) - {"matches_script", "lines", "audio_issues", "times", "text_checked"} - PICTURE
        if unknown:
            raise ValueError(f"{sid}: unknown fields {sorted(unknown)}")
        picture = {k: update.pop(k) for k in PICTURE & set(update)}
        if picture.get("picture_issues") and "picture_ok" not in picture:
            picture["picture_ok"] = False
        if picture.get("picture_ok") is True and "picture_issues" not in picture:
            picture["picture_issues"] = []
        sound = _sound(p, shots[sid], update) if update else None
        checked.append((sid, sound, picture))
    pictures = {sid: picture for sid, _, picture in checked if picture}
    for sid, picture in pictures.items():
        look.checked(p, sid, picture, pictures)
    for sid, sound, picture in checked:          # nothing is written unless every entry is right
        if sound:
            write(*sound)
        if picture:
            look.note(p, sid, picture, pictures)
        qa = read(p.path("clips", f"{sid}.qa.json"), {})
        if sound and qa.get("lines"):
            for doubt in _doubts(qa["lines"], read(_asr_file(p, sid), {})):
                print(f"  {sid} 字幕核对：{doubt}")
        seen = read(look.record_path(p, sid), {})
        print(f"{sid}: {dialogue.status(qa)} · {look.status(seen)}")
        if picture.get("picture_ok") is True and seen.get("hints"):     # said back, so none is passed over unread
            print("  按没问题处理的自动提示：" + "；".join(h["text"].split("：")[0] for h in seen["hints"]))
        if qa.get("matches_script") is True and "lines" not in qa and shots[sid].get("dialogue") and qa.get("audio") \
                and not dialogue.heard_lines(shots[sid], dialogue.heard(p, sid, qa)):
            print("  识别结果对不上脚本的每一句，字幕时间按音量估算，可能不准：用 times 写明每句的起止")


def _doubts(lines: list[dict], heard: dict) -> list[str]:
    """Where recorded subtitle lines differ from what was heard, in words or in time."""
    chars = heard.get("chars") or []
    if not chars:
        return []
    out = differences("".join(l["text"] for l in lines),
                      "".join(ph["text"] for ph in heard.get("phrases") or phrases(chars) if not ph.get("suspect")))
    try:
        spans = align_lines([l["text"] for l in lines], chars)
    except ValueError as error:
        return out + [str(error)]
    return out + [f"「{l['text']}」记在 {l['start']:.2f}–{l['end']:.2f}s，听到是在 {a:.2f}–{b:.2f}s"
                  for l, (a, b) in zip(lines, spans) if max(abs(l["start"] - a), abs(l["end"] - b)) > OFF_TIME]


def _sound(p: Project, shot: dict, update: dict) -> tuple[Path, dict]:
    """(the take's qa file, its record with the sound verdict applied), checked against the current take."""
    sid = shot["id"]
    file = p.path("clips", f"{sid}.qa.json")
    qa = read(file, {})
    if not qa:
        raise FileNotFoundError(f"{sid}: no {file.name}; run qa or listen first")
    clip = p.path("clips", f"{sid}.mp4")
    if not clip.exists() or qa.get("source") != version(clip):
        raise ValueError(f"{sid}: 这一版片段还没听过（或已换片），先运行 listen {p.name} --shots {sid}")
    heard = read(_asr_file(p, sid), {})
    if qa.get("audio") and not qa.get("silent") and heard.get("source") != qa.get("source"):
        raise ValueError(f"{sid}: 这一版片段还没听过（或已换片），先运行 listen {p.name} --shots {sid}")
    if update.get("lines") == "asr":
        update["lines"] = [{"text": ph["text"], "start": ph["start"], "end": ph["end"]}
                           for ph in heard.get("phrases", []) if not ph.get("suspect")]
    if "times" in update:
        times = update.pop("times")
        lines = shot.get("dialogue", [])
        if times == "asr":
            times = align_lines([d["line"] for d in lines], heard.get("chars", []))
        if len(times) != len(lines):
            raise ValueError(f"{sid}: {len(lines)} scripted lines but {len(times)} times")
        update["lines"] = [{"who": d.get("speaker") or d.get("who"), "text": d["line"], "start": a, "end": b}
                           for d, (a, b) in zip(lines, times)]
    for line in update.get("lines") or []:
        if not (line.get("text") and 0 <= line["start"] < line["end"] <= qa["clip_seconds"] + 0.05):
            raise ValueError(f"{sid}: bad line {line}")
    checked, found = update.pop("text_checked", False), heard.get("phrases") or phrases(heard.get("chars", []))
    known = [creative.spoken("".join(texts)) for texts in ([d["line"] for d in shot.get("dialogue", [])],
                                                           [ph["text"] for ph in found])]
    odd = [l["text"] for l in update.get("lines") or [] if not any(creative.spoken(l["text"]) in k for k in known)]
    if odd and checked is not True:
        raise ValueError(f"{sid}: 字幕「{'」「'.join(odd)}」和脚本、识别结果都对不上（听到的是「"
                         f"{''.join(ph['text'] for ph in found) or '没有人声'}」）：看是不是写错了字、写错了镜号；"
                         f"回听过确实这么说，加 \"text_checked\": true")
    if "audio_issues" in update and not isinstance(update["audio_issues"], list):
        raise ValueError(f"{sid}: audio_issues must be a list")
    return file, {**qa, **update}
