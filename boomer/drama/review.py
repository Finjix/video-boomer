"""Final review material from the exported MP4, plus cut and pacing measurements."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from boomer.drama import creative, edit, media
from boomer.drama.project import Project, write

FAST_CPS = 7.0
FAST_SUB_CPS = 8.0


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
    group = [x for x in rows if x["cast_in_frame"] >= 2]
    rates = [x["cps"] for x in rows if x["cps"]]
    return {"duration": round(total, 2), "limit": p.brief["max_seconds"], "within_limit": total <= p.brief["max_seconds"],
            "lufs": mix.get("input_i"), "true_peak": mix.get("input_tp"),
            "shots": len(rows), "avg_shot": round(sum(x["seconds"] for x in rows) / max(1, len(rows)), 2),
            "silent_shots": [x["id"] for x in silent], "silent_seconds": round(sum(x["seconds"] for x in silent), 2),
            "group_shots": f"{len(group)}/{len(rows)}",
            "cps_median": sorted(rates)[len(rates) // 2] if rates else None,
            "slow_shots": [x["id"] for x in rows if x["cps"] and x["cps"] < 4.5],
            "fast_shots": [x["id"] for x in rows if x["cps"] and x["cps"] > FAST_CPS],
            "fast_subs": [f"{a:.1f}s「{text}」{creative.chars(text) / (b - a):.1f} 字/秒" for a, b, text in edit.subtitle_events(edl)
                          if b > a and creative.chars(text) / (b - a) > FAST_SUB_CPS],
            "sizes": sorted({x["size"] for x in rows}), "ots_shots": [x["id"] for x in rows if x["ots"]],
            "rows": rows}


def frames_and_sheets(p: Project, video: Path, timeline) -> list[Path]:
    return media.frame_sheets(video, p.path("review", "final_frames"), p.path("review", "final_sheet"),
                              width=640, shot_at=lambda t: _shot_at(timeline, t))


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
    with ThreadPoolExecutor(max_workers=3) as pool:
        sound = pool.submit(listening_material, p, video, timeline)
        frames = pool.submit(frames_and_sheets, p, video, timeline)
        cuts = pool.submit(edit.check_cuts, p, video, edl)
        result = {
            "video": str(video), "subtitles": str(p.path("final", f"{p.name}.srt")),
            "metrics": metrics(p, edl, video), "speech_cuts": edit.check_speech_cuts(p, edl),
            "cuts": cuts.result(), "audio": sound.result(), "sheets": [str(f) for f in frames.result()],
        }
    write(p.path("review", "final_review.json"), result)
    write(p.path("review", "final_review.md"), markdown(result))
    return result


def markdown(r: dict) -> str:
    m = r["metrics"]
    out = [f"# 成片复核 {Path(r['video']).name}", "",
           f"- 时长 {m['duration']}s，{'符合' if m['within_limit'] else '超过'} {m['limit']}s 上限",
           f"- 共 {m['shots']} 镜，平均 {m['avg_shot']}s，多人同框 {m['group_shots']}，无对白 {len(m['silent_shots'])} 镜",
           f"- 成片混音 {r['audio']['mix'] or '无音轨'}",
           f"- 实测响度 {m['lufs'] or '—'} LUFS，真峰值 {m['true_peak'] or '—'} dBTP",
           f"- 对照字幕 {r['subtitles']}",
           f"- 联系表共 {len(r['sheets'])} 张，见 review/final_sheet_*.jpg",
           "", "## 听看要点", "",
           "先听整条混音，核对对白、角色声线、首尾字、背景音乐和接缝。"
           "有疑问时听 review/final_audio/镜号.wav，再对照字幕和联系表。"
           "看开头能否抓住人，关键动作是否清楚，人物和道具是否接得上，字幕和警示语是否遮挡画面。"
           "台词是否只说画面给不了的，有没有复述前情或替观众解释。",
           "", "下表列出源片听看状态。语速和切点由时间码及能量估算，成片仍需实际听看。", ""]
    issues = [*r["cuts"], *r["speech_cuts"]]
    issues += [f"语速可能偏快 {', '.join(m['fast_shots'])}"] if m["fast_shots"] else []
    issues += [f"字幕偏快 {s}" for s in m["fast_subs"]]
    issues += [f"{x['id']} {issue}" for x in m["rows"] for issue in x["audio_issues"]]
    issues += [f"{x['id']} 画面：{issue}" for x in m["rows"] for issue in x["picture_issues"]]
    issues += [f"{x['id']} 画面有问题（没写明）" for x in m["rows"] if x["picture"] == "画面有问题" and not x["picture_issues"]]
    unseen = [x["id"] for x in m["rows"] if x["picture"] == "画面待看"]
    issues += [f"画面待看（还没用 look 看过并记录）：{', '.join(unseen)}"] if unseen else []
    out += [f"- {item}" for item in issues] or ["自动检查未发现明显的切点或语速问题。"]
    out += ["", "| 镜 | 起点 | 时长 | 倍速 | 景别 | 运镜 | 源片声音 | 源片画面 | 估算字/秒 |",
            "|---|---|---|---|---|---|---|---|---|"]
    out += [f"| {x['id']} | {x['start']} | {x['seconds']} | {x['speed']} | {x['size']} | "
            f"{x['moves']} | {x['source_audio']} | {x['picture']} | {x['cps'] or '—'} |" for x in m["rows"]]
    return "\n".join(out) + "\n"
