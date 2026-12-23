"""Final review material from the exported MP4, plus cut and pacing measurements."""
from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from boomer.drama import creative, edit, media
from boomer.drama.project import Project, write

FAST_CPS = 9.0         # over the seconds actually spoken: normal lines measured 6-9 when the film played at 1.2x
FAST_SUB_CPS = 8.0
QUIET = 6.0            # seconds of the film with no line: long enough to say so
SAME_FACE = 0.45       # faces either side of a cut this alike are one person ...
JUMP_SIZE = 1.3        # ... and a cut that keeps their size within this ratio ...
JUMP_SHIFT = 0.6       # ... and moves them less than this many face heights reads as a jump, not a new shot
JUMP_FACE = 40         # px at 720p: a smaller face says nothing about it


def _timeline(edl: dict) -> list[tuple[float, float, dict]]:
    frame = int(bool(edl.get("cover_frame")))
    out = []
    for r in edl["shots"]:
        end = frame + edit.frames(r)
        out.append((frame / edit.FPS, end / edit.FPS, r))
        frame = end
    return out


def _shot_at(timeline, t: float) -> str:
    for a, b, r in timeline:
        if a <= t < b:
            return r["id"]
    return timeline[-1][2]["id"] if timeline and t >= timeline[-1][1] else "cover"


def metrics(p: Project, edl: dict, video: Path) -> dict:
    """Use the rendered timeline, even if a source QA record has since been edited."""
    script = {s["id"]: s for s in p.script()["shots"]}
    timeline = _timeline(edl)
    rows = []
    for a, b, r in timeline:
        sid = r["id"].split(".")[0]
        shot = script.get(sid, {})
        qa = r.get("qa", {})
        start, end = r.get("voice") or [0, 0]
        talk = qa.get("speech_seconds", max(0, min(end, r["out"]) - max(start, r["in"]))) / r.get("speed", 1.0)
        chars = sum(creative.chars(sub["text"]) for sub in r["subs"])
        rows.append({"id": r["id"], "start": round(a, 2), "seconds": round(b - a, 2), "speed": r.get("speed", 1.0),
                     "size": creative.shot_size(shot), "ots": "过肩" in shot.get("shot", ""),
                     "moves": "/".join(sorted(creative.camera_moves(shot))) or "固定",
                     "cast_in_frame": len(set(shot.get("cast", []))), "talks": edit.has_speech(r),
                     "source_audio": qa.get("status", "未标注"), "audio_issues": qa.get("audio_issues") or [],
                     "picture": qa.get("picture", "画面待看"), "picture_issues": qa.get("picture_issues") or [],
                     "cps": round(chars / talk, 1) if chars and talk > 0.2 else None})
    video_info = media.probe(video)
    total = float(video_info["format"]["duration"])
    mix = edit.loudness(video) if any(s["codec_type"] == "audio" for s in video_info["streams"]) else {}
    silent = [x for x in rows if not x["talks"]]
    lines = [(a, b) for a, b, _ in edit.subtitle_events(edl)]
    edges = [0.0, *(b for _, b in lines)], [*(a for a, _ in lines), timeline[-1][1]]
    quiet = [(a, b) for a, b in zip(*edges) if b - a >= QUIET]
    group = [x for x in rows if x["cast_in_frame"] >= 2]
    rates = [x["cps"] for x in rows if x["cps"]]
    return {"duration": round(total, 2), "natural": round(edit.natural_seconds(edl), 2), "limit": p.max_seconds,
            "within_limit": edit.over_limit(p, edl) <= 0,
            "lufs": mix.get("input_i"), "true_peak": mix.get("input_tp"),
            "shots": len(rows), "avg_shot": round(sum(x["seconds"] for x in rows) / max(1, len(rows)), 2),
            "first_line": round(lines[0][0], 1) if lines else None,
            "quiet": [f"{a:.1f}-{b:.1f}s" for a, b in quiet],
            "silent_shots": [x["id"] for x in silent], "silent_seconds": round(sum(x["seconds"] for x in silent), 2),
            "group_shots": f"{len(group)}/{len(rows)}",
            "cps_median": sorted(rates)[len(rates) // 2] if rates else None,
            "slow_shots": [x["id"] for x in rows if x["cps"] and x["cps"] < 4.5],
            "fast_shots": [x["id"] for x in rows if x["cps"] and x["cps"] > FAST_CPS],
            "fast_subs": [f"{a:.1f}s「{text}」{creative.chars(text) / (b - a):.1f} 字/秒" for a, b, text in edit.subtitle_events(edl)
                          if b > a and creative.chars(text) / (b - a) > FAST_SUB_CPS],
            "sizes": sorted({x["size"] for x in rows}), "ots_shots": [x["id"] for x in rows if x["ots"]],
            "rows": rows}


def _same_framing(before, after) -> bool:
    """Whether everyone seen on both sides of a cut (BGR frames at 720p) stays about the same size and place."""
    from boomer.drama import faces
    pairs = []
    old, new = faces.detect(before, JUMP_FACE), faces.detect(after, JUMP_FACE)
    for f in old:
        g = max(new, key=lambda g: float(f["feature"] @ g["feature"]), default=None)
        if g is None or float(f["feature"] @ g["feature"]) < SAME_FACE:
            continue
        (x, y, w, h), (u, v, m, n) = f["box"], g["box"]
        shift = ((x + w / 2 - u - m / 2) ** 2 + (y + h / 2 - v - n / 2) ** 2) ** 0.5
        pairs.append(max(h, n) / min(h, n) <= JUMP_SIZE and shift <= JUMP_SHIFT * max(h, n))
    return bool(pairs) and all(pairs)


def cut_board(p: Project, video: Path, edl: dict) -> tuple[Path | None, list[str]]:
    """(review/cuts.jpg: the frames either side of every cut, hints on cuts that keep the framing). A cut inside one
    place where nobody changes size or position looks like a dropped piece of film; the reviewer judges it there."""
    import cv2
    import numpy as np
    from PIL import Image
    from boomer.drama import look
    timeline = _timeline(edl)
    if len(timeline) < 2:
        return None, []
    w, h = (1280, 720) if p.brief["aspect"] == "16:9" else (720, 1280)
    small = (230 if w > h else 300) / h
    cuts = [round(b * edit.FPS) for _, b, _ in timeline[:-1]]
    wanted = sorted({i for c in cuts for i in (max(0, c - 2), c + 1)})
    select = "+".join(f"eq(n\\,{i})" for i in wanted)
    raw = subprocess.run([media.FFMPEG, "-v", "error", "-i", str(video), "-map", "0:v:0", "-vf",
                          f"select='{select}',scale={w}:{h}", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt",
                          "bgr24", "-"], capture_output=True).stdout
    shown = np.frombuffer(raw, np.uint8, count=len(raw) // (w * h * 3) * (w * h * 3)).reshape(-1, h, w, 3)
    if len(shown) != len(wanted):                    # shorter than its EDL: check_cuts says so
        return None, []
    at = dict(zip(wanted, shown))
    place = {x["id"]: x.get("location") for x in p.script()["shots"]}
    faces_on = os.environ.get("VIDEO_BOOMER_VISION", "1") != "0"
    hints, cells = [], []
    for c, (_, t, r), (_, _, n) in zip(cuts, timeline, timeline[1:]):
        before, after = at[max(0, c - 2)], at[c + 1]
        same = place.get(r["id"].split(".")[0]) == place.get(n["id"].split(".")[0])
        jump = False
        try:
            jump = same and faces_on and _same_framing(before, after)
        except Exception as error:                   # an aid: without it the board is still looked at
            faces_on = False
            hints.append(f"切点的人脸检测没运行（{error}）：跳帧只能看 review/cuts.jpg")
        if jump:
            hints.append(f"{r['id']}→{n['id']} {t:.2f}s 切换前后人物大小和位置几乎一样，看着像跳帧：看 review/cuts.jpg，"
                         f"确实像就改入出点，或换其中一镜的景别、机位")
        pair = cv2.resize(np.hstack([before, np.zeros((h, 8, 3), np.uint8), after]), None, fx=small, fy=small,
                          interpolation=cv2.INTER_AREA)
        cells.append((Image.fromarray(pair[:, :, ::-1].copy()), f"{r['id']}→{n['id']} {t:.2f}s" + ("（像跳帧）" if jump else "")))
    return look.draw_rows([("每个切点：切前一帧 / 切后一帧", cells)], p.path("review", "cuts.jpg"), width=2520), hints


def frames_and_sheets(p: Project, video: Path, timeline) -> list[Path]:
    return media.frame_sheets(video, p.path("review", "final_frames"), p.path("review", "final_sheet"),
                              width=640, shot_at=lambda t: _shot_at(timeline, t))


def story(p: Project, edl: dict) -> list[dict]:
    """What each shot was meant to tell, beside when it plays and what is said, to read against the film."""
    s = p.script()
    script = {x["id"]: x for x in s["shots"]}
    names = {c["id"]: c.get("name") or c["id"] for c in s.get("cast", [])}
    said: dict[str, list[str]] = {}
    times = _timeline(edl)
    for a, b, text in edit.subtitle_events(edl):
        said.setdefault(_shot_at(times, (a + b) / 2), []).append(text)
    return [{"id": r["id"], "start": round(a, 1), "end": round(b, 1), "said": said.get(r["id"], []),
             "cast": [names.get(w, w) for w in (script.get(r["id"].split(".")[0]) or {}).get("cast") or []],
             **{k: (script.get(r["id"].split(".")[0]) or {}).get(k, "") for k in ("logic", "must_show")}}
            for a, b, r in times]


def listening_material(p: Project, video: Path, timeline) -> dict:
    """Listen to the whole encoded mix first. Per-shot files isolate a suspect cut without the next onset."""
    folder = p.path("review", "final_audio")
    mix = media.audio_proxy(video, folder / "mix.wav")
    spans = [(folder / f"{r['id']}.wav", a, b) for a, b, r in timeline] if mix else []
    if mix:
        media.audio_slices(mix, spans)
    return {"mix": str(mix) if mix else None,
            "shots": [{"id": dst.stem, "start": round(a, 4), "end": round(b, 4), "audio": str(dst)}
                      for dst, a, b in spans]}


def run(p: Project, video: Path | None = None) -> dict:
    """Review material of the exported MP4, timed by the EDL it was cut from (edit.exported), not a newer edl.json."""
    edl = edit.exported(p)
    video = video or p.path("final", f"{p.name}_{p.brief['aspect'].replace(':', 'x')}.mp4")
    timeline = _timeline(edl)
    with ThreadPoolExecutor(max_workers=4) as pool:
        sound = pool.submit(listening_material, p, video, timeline)
        frames = pool.submit(frames_and_sheets, p, video, timeline)
        cuts = pool.submit(edit.check_cuts, p, video, edl)
        pairs = pool.submit(cut_board, p, video, edl)
        result = {
            "video": str(video), "subtitles": str(p.path("final", f"{p.name}.srt")),
            "metrics": metrics(p, edl, video), "speech_cuts": edit.check_speech_cuts(p, edl),
            "subtitle_doubts": edit.subtitle_doubts(p, edl),
            "cuts": cuts.result(), "jumps": pairs.result()[1],
            "cut_board": str(pairs.result()[0]) if pairs.result()[0] else None, "story": story(p, edl),
            "audio": sound.result(), "sheets": [str(f) for f in frames.result()],
        }
    write(p.path("review", "final_review.json"), result)
    write(p.path("review", "final_review.md"), markdown(result))
    return result


def markdown(r: dict) -> str:
    m = r["metrics"]
    out = [f"# 成片复核 {Path(r['video']).name}", "",
           f"- 时长 {m['duration']}s，未加速 {m['natural']}s，{'符合' if m['within_limit'] else '超过'} {m['limit']}s 上限",
           f"- 共 {m['shots']} 镜，平均 {m['avg_shot']}s，多人同框 {m['group_shots']}，无对白 {len(m['silent_shots'])} 镜",
           f"- 第一句台词在 {m['first_line']}s" if m["first_line"] is not None else "- 全片没有台词",
           f"- 成片混音 {r['audio']['mix'] or '无音轨'}",
           f"- 实测响度 {m['lufs'] or '—'} LUFS，真峰值 {m['true_peak'] or '—'} dBTP",
           f"- 对照字幕 {r['subtitles']}",
           f"- 联系表共 {len(r['sheets'])} 张，见 review/final_sheet_*.jpg",
           *([f"- 每个切点前后各一帧，见 {r['cut_board']}"] if r["cut_board"] else []),
           "", "## 听看要点", "",
           "先听整条混音，核对对白、角色声线、首尾字、背景音乐和接缝。"
           "有疑问时听 review/final_audio/镜号.wav，再对照字幕和联系表。"
           "看开头能否抓住人，关键动作是否清楚，人物和道具是否接得上，字幕和警示语是否遮挡画面。"
           "台词是否只说画面给不了的，有没有复述前情或替观众解释。",
           "", "下表列出源片听看状态。语速和切点由时间码及能量估算，成片仍需实际听看。", ""]
    issues = [*r["cuts"], *r["jumps"], *r["speech_cuts"], *(f"字幕和脚本不一样：{x}" for x in r["subtitle_doubts"])]
    issues += [f"{', '.join(m['quiet'])} 没有台词，看画面撑不撑得住"] if m["quiet"] else []
    issues += [f"语速可能偏快 {', '.join(m['fast_shots'])}"] if m["fast_shots"] else []
    issues += [f"字幕偏快 {s}" for s in m["fast_subs"]]
    issues += [f"{x['id']} {issue}" for x in m["rows"] for issue in x["audio_issues"]]
    issues += [f"{x['id']} 画面：{issue}" for x in m["rows"] for issue in x["picture_issues"]]
    issues += [f"{x['id']} 画面有问题（没写明）" for x in m["rows"] if x["picture"] == "画面有问题" and not x["picture_issues"]]
    unseen = [x["id"] for x in m["rows"] if x["picture"] == "画面待看"]
    issues += [f"画面待看（还没用 look 看过并记录）：{', '.join(unseen)}"] if unseen else []
    out += [f"- {item}" for item in issues] or ["自动检查未发现明显的切点或语速问题。"]
    def cell(text) -> str:
        return str(text).replace("|", "/").replace("\n", " ") or "—"
    out += ["", "## 故事核对", "", "只看画面和字幕，逐镜对：该在的人在不在，该拍清的看不看得清，因果断没断。", "",
            "| 镜 | 时间 | 该入画的人 | 因果 | 必须拍清 | 字幕 |", "|---|---|---|---|---|---|"]
    out += [f"| {x['id']} | {x['start']}-{x['end']}s | {cell('、'.join(x['cast']))} | {cell(x['logic'])} | {cell(x['must_show'])} | "
            f"{cell(' / '.join(x['said']))} |" for x in r["story"]]
    out += ["", "## 逐镜数据", "", "| 镜 | 起点 | 时长 | 倍速 | 景别 | 运镜 | 源片声音 | 源片画面 | 估算字/秒 |",
            "|---|---|---|---|---|---|---|---|---|"]
    out += [f"| {x['id']} | {x['start']} | {x['seconds']} | {x['speed']} | {x['size']} | "
            f"{x['moves']} | {x['source_audio']} | {x['picture']} | {x['cps'] or '—'} |" for x in m["rows"]]
    return "\n".join(out) + "\n"
