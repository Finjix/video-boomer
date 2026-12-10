"""Final-cut review: frames every 0.5 s (2 fps) on labelled contact sheets, pacing metrics, and a Gemini pass.

`python -m boomer.drama review NAME` writes review/final_frames/*.jpg, review/final_sheet_NN.jpg (12 frames = 6 s per
sheet, each frame labelled with its time and shot), review/final_review.json and review/final_review.md. The main
agent then looks at every sheet itself; Gemini's findings are leads to verify, not verdicts.
"""
from __future__ import annotations

import math
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from boomer import gemini
from boomer.drama import creative, edit, media
from boomer.drama.project import Project, read, write

FPS = 2                # frames per second pulled from the cut
PER_SHEET = 12         # 4 x 3 frames, 6 s of film per sheet
STILL_BG = 4.0         # media.corner_motion (on the cut) below this in a snowy shot: check that the snow really moves
                       # (white flakes over snowy ground also read low, so this is a lead to look at, not a verdict)

REVIEW_PROMPT = """你是《无尽冬日》买量短剧成片终审。附件是成片按每秒 2 帧抽出的全部画面（拼成若干张联系表，每格左上角标了
成片时间和镜头号），以及成片音频。剪辑表摘要：
{summary}
逐帧检查并只报告真实存在的问题：
1) 画面：人物崩坏（脸、手、肢体）、同一角色在不同镜头外观不一致、穿帮（多余人物/文字/乱码）、字幕遮挡人脸或与警示语重叠、
   画面卡顿/静帧、跳切导致动作突变、构图与剧情不符；背景和飘雪是否真的在动（对比相邻几格，雪花位置完全不变就是静止贴图）；背景里的群演、路人、窗内人物是否全程定格不动（像照片）；
2) 节奏与投放逻辑：前 3 秒钩子是否成立；有没有拖沓、没人说话的空镜头；说话是否够快；多人同框是否足够；
   镜头语言是否够丰富（景别变化、过肩正反打、每镜的运镜是否真的做出来了，有没有显得平）；
   剧情链条是否按方向走完、好懂（方向：{direction}）；因果是否成立：每句台词是否对得上画面里的动作，面板/屏幕状态是否
   按动作顺序变化，数字前后是否一致，人物有没有瞬移；
3) 声音：台词是否与字幕一致、有无被截断（重点听每个切点前的最后一个字是否说完）、BGM 是否盖住台词、音量是否突变。
只输出 JSON：{{"issues":[{{"time":"秒或区间","shot":"镜头号","kind":"picture|pace|sound|subtitle|logic","severity":1-3,
"what":"问题","fix":"建议"}}],"pace_verdict":"一句话评价节奏","hook_ok":true,"overall":"ok|fix"}}"""


def _timeline(edl: dict) -> list[tuple[float, float, dict]]:
    t = 1 / edit.FPS if edl.get("cover_frame") else 0.0
    out = []
    for r in edl["shots"]:
        out.append((t, t + edit.span(r), r))
        t += edit.span(r)
    return out


def _shot_at(timeline, t: float) -> str:
    for a, b, r in timeline:
        if a <= t < b:
            return r["id"]
    return "tail" if timeline and t >= timeline[-1][1] else "cover"


def metrics(p: Project, edl: dict, video: Path) -> dict:
    """Numbers the reviewer checks against the brief: length, shot pace, silent and group shots, heard speech rate."""
    script = {s["id"]: s for s in p.script()["shots"]}
    timeline = _timeline(edl)
    rows = []
    for a, b, r in timeline:
        sid = r["id"].split(".")[0]
        shot = script.get(sid, {})
        qa = read(p.path("clips", f"{sid}.qa.json"), {})
        lines = [l for l in qa.get("lines", []) if l.get("text") and l["end"] > r["in"] and l["start"] < r["out"]]
        talk = sum(min(l["end"], r["out"]) - max(l["start"], r["in"]) for l in lines) / r.get("speed", 1.0)
        chars = sum(len(edit.clean_text(l["text"]).replace(" ", "")) for l in lines)
        rows.append({"id": r["id"], "start": round(a, 2), "seconds": round(b - a, 2), "speed": r.get("speed", 1.0),
                     "size": creative.shot_size(shot), "ots": "过肩" in shot.get("shot", ""),
                     "moves": "/".join(sorted(creative.camera_moves(shot))) or "固定",
                     "bg_motion": media.corner_motion(video, a + 1 / edit.FPS, max(0.3, b - a - 2 / edit.FPS)),
                     "snowy": edit.is_snowy(p, shot) and r.get("snow_fx", True) is not False,
                     "cast_in_frame": len(set(shot.get("cast", []))), "talks": bool(r["subs"]),
                     "heard_cps": round(chars / talk, 1) if talk > 0.2 else None})
    total = media.duration(video)
    silent = [x for x in rows if not x["talks"]]
    group = [x for x in rows if x["cast_in_frame"] >= 2]
    rates = [x["heard_cps"] for x in rows if x["heard_cps"]]
    return {"duration": round(total, 2), "limit": p.brief["max_seconds"], "within_limit": total <= p.brief["max_seconds"],
            "shots": len(rows), "avg_shot": round(sum(x["seconds"] for x in rows) / max(1, len(rows)), 2),
            "silent_shots": [x["id"] for x in silent], "silent_seconds": round(sum(x["seconds"] for x in silent), 2),
            "group_shots": f"{len(group)}/{len(rows)}",
            "heard_cps_median": sorted(rates)[len(rates) // 2] if rates else None,
            "slow_shots": [x["id"] for x in rows if x["heard_cps"] and x["heard_cps"] < 4.5],
            "sizes": sorted({x["size"] for x in rows}), "ots_shots": [x["id"] for x in rows if x["ots"]],
            "moves": sorted({m for x in rows for m in x["moves"].split("/")}),
            "camera_problems": creative.camera_problems(list(script.values())),
            "still_background": [x["id"] for x in rows if x["snowy"] and x["bg_motion"] < STILL_BG],
            "rows": rows}


def frames_and_sheets(p: Project, video: Path, timeline) -> list[Path]:
    from PIL import Image, ImageDraw, ImageFont
    folder = p.path("review", "final_frames")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    # for each k, the cut frame nearest k / FPS seconds (the cut's frame rate need not be a multiple of FPS), so frame k
    # is labelled k / FPS to within half a cut frame
    pick = f"eq(n\\,round(round(n*{FPS}/{edit.FPS})*{edit.FPS}/{FPS}))"
    media.run([media.FFMPEG, "-v", "error", "-y", "-i", video, "-map", "0:v:0", "-vf",
               f"select={pick},scale=640:-2", "-fps_mode", "passthrough", "-q:v", "3",
               folder / "f_%04d.jpg"])
    frames = sorted(folder.glob("f_*.jpg"))
    for old in p.path("review").glob("final_sheet_*.jpg"):
        old.unlink()
    try:
        font = ImageFont.truetype("arial.ttf", 22)
    except OSError:
        font = ImageFont.load_default()
    sheets = []
    for n in range(math.ceil(len(frames) / PER_SHEET)):
        batch = frames[n * PER_SHEET:(n + 1) * PER_SHEET]
        with Image.open(batch[0]) as im:
            w, h = im.size
        sheet = Image.new("RGB", (w * 4, h * 3), "black")
        draw = ImageDraw.Draw(sheet)
        for i, f in enumerate(batch):
            k = n * PER_SHEET + i
            t = k / FPS
            with Image.open(f) as im:
                sheet.paste(im, ((i % 4) * w, (i // 4) * h))
            label = f"{t:5.1f}s {_shot_at(timeline, t)}"
            x, y = (i % 4) * w + 6, (i // 4) * h + 6
            draw.rectangle([x - 4, y - 2, x + 150, y + 26], fill="black")
            draw.text((x, y), label, fill="yellow", font=font)
        out = p.path("review", f"final_sheet_{n + 1:02d}.jpg")
        sheet.save(out, quality=85)
        sheets.append(out)
    return sheets


# Gemini is not told the expected line: given it, it writes the line back whether or not it was said (it did so for a
# clip of pure test tones). It transcribes blind; the comparison with the subtitles is done here.
LISTEN_PROMPT = """这是《无尽冬日》（冰雪末日生存游戏：熔炉、幸存者、领主、营地）买量短剧成片里一个镜头的音频，只有这一个镜头，
从它的第一帧到切走的那一帧。逐字转写听到的中文台词（只写真的听到的字，听不清的字用 ? 代替，没有人说话就写空字符串），
并判断：第一个字是否完整（声母没被切掉）、最后一个字是否说完（没有被切掉半个字、没有戛然而止）。背景人声、喘气、欢呼不算台词。
只输出 JSON：{"heard":"","first_word_ok":true,"last_word_ok":true,"note":""}"""
MATCH = 0.75           # heard vs subtitle similarity (characters) below this is flagged


def listen(p: Project, video: Path, edl: dict, workers: int = 8) -> list[dict]:
    """Each dialogue shot's own stretch of the final mix, transcribed blind on its own (several clips in one Gemini
    request get mixed up) and compared with its subtitles: is every line there, the first and the last word whole?
    Leads to verify by ear, like Gemini's other findings."""
    from difflib import SequenceMatcher
    folder = p.path("review", "final_audio")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    todo = [(a, b, r) for a, b, r in _timeline(edl) if r.get("subs")]

    def one(item) -> dict:
        a, b, r = item
        clip = media.audio_proxy(video, folder / f"{r['id']}.mp3", start=a, length=b - a + 0.08)
        expect = " ".join(x["text"] for x in r["subs"])
        row = {"id": r["id"], "start": round(a, 2), "expect": expect}
        try:
            row.update(gemini.generate([LISTEN_PROMPT, clip], json_out=True, thinking="low"))
        except Exception as error:        # one failed request should not cost the whole review
            row["error"] = str(error)[:200]
            return row
        said, want = creative.spoken(str(row.get("heard", ""))), creative.spoken(expect)
        row["match"] = round(SequenceMatcher(None, want, said).ratio(), 2) if want else 1.0
        row["suspect"] = (row["match"] < MATCH or row.get("first_word_ok") is False
                          or row.get("last_word_ok") is False or (want[-1:] not in said[-2:] if said else True))
        return row
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, todo))


def run(p: Project, video: Path | None = None, ask_gemini: bool = True) -> dict:
    """The review of a final cut. The Gemini requests (the whole-film pass and one per dialogue shot) are sent first and
    run while the local checks (metrics, cut and speech checks) are computed."""
    edl = read(p.path("edl.json"))
    video = video or p.path("final", f"{p.name}_{p.brief['aspect'].replace(':', 'x')}.mp4")
    timeline = _timeline(edl)
    sheets = frames_and_sheets(p, video, timeline)
    result = {"video": str(video), "sheets": [str(s) for s in sheets]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        if ask_gemini:
            audio = media.audio_proxy(video, p.path("review", "final_audio.mp3"))
            direction = " ".join(p.brief.get("direction", "").split())[:600]
            whole = pool.submit(lambda: gemini.generate(
                [REVIEW_PROMPT.format(summary=_summary(p, edl), direction=direction), *sheets, audio],
                json_out=True, thinking="high"))
            heard = pool.submit(listen, p, video, edl)
        result["metrics"] = metrics(p, edl, video)
        result["cuts"] = edit.check_cuts(p, video)
        result["speech_cuts"] = edit.check_speech_cuts(p, edl)
        if ask_gemini:
            result["listen"] = heard.result()
            try:
                result["gemini"] = whole.result()
            except Exception as error:
                result["gemini_error"] = str(error)[:300]
    write(p.path("review", "final_review.json"), result)
    write(p.path("review", "final_review.md"), markdown(result))
    return result


def _summary(p: Project, edl: dict) -> str:
    """The cut, shot by shot, for Gemini's whole-film pass (from the script and the EDL; no video analysis)."""
    script = {s["id"]: s for s in p.script()["shots"]}
    out = []
    for a, b, r in _timeline(edl):
        shot = script.get(r["id"].split(".")[0], {})
        out.append(f"{r['id']} {a:.1f}s 起 {b - a:.1f}s {creative.shot_size(shot)}{'过肩' if '过肩' in shot.get('shot', '') else ''} "
                   f"运镜{'/'.join(sorted(creative.camera_moves(shot))) or '固定'} 同框{len(set(shot.get('cast', [])))}人 "
                   + ("有台词" if r["subs"] else "无台词"))
    return "\n".join(out)


def markdown(r: dict) -> str:
    m = r["metrics"]
    out = [f"# 成片审核 {Path(r['video']).name}", "",
           f"- 时长 {m['duration']}s / 上限 {m['limit']}s：{'OK' if m['within_limit'] else '超时'}",
           f"- 镜头 {m['shots']} 个，平均 {m['avg_shot']}s；多人同框 {m['group_shots']}",
           f"- 无台词镜头 {len(m['silent_shots'])} 个（{', '.join(m['silent_shots']) or '无'}），共 {m['silent_seconds']}s",
           f"- 听感语速中位数 {m['heard_cps_median']} 字/秒；偏慢（<4.5）：{', '.join(m['slow_shots']) or '无'}",
           f"- 景别 {len(m['sizes'])} 种（{'、'.join(m['sizes'])}）；过肩 {len(m['ots_shots'])} 镜；运镜 {'、'.join(m['moves'])}",
           f"- 镜头语言检查：{'ok' if not m['camera_problems'] else '; '.join(m['camera_problems'])}",
           f"- 背景/雪花疑似静止（角落运动 <{STILL_BG}）：{', '.join(m['still_background']) or '无'}"
           "（逐镜按 0.5 秒间隔对比背景截图核实）",
           f"- 切点：{'clean' if not r['cuts'] else '; '.join(r['cuts'])}",
           f"- 台词完整（切点不压在人声上）：{'clean' if not r.get('speech_cuts') else '; '.join(r['speech_cuts'])}",
           f"- 抽帧（每秒 2 帧）联系表：{len(r['sheets'])} 张，review/final_sheet_*.jpg（主审须逐张看完）", ""]
    heard = r.get("listen") or []
    if heard:
        flagged = [x for x in heard if x.get("error") or x.get("suspect")]
        out += [f"## 逐镜听台词（成片按镜头切出音频，不给字幕单独转写，再和字幕对比；review/final_audio/*.mp3）："
                f"{len(flagged)}/{len(heard)} 镜有疑点",
                "疑点要自己听那一段核实（同音字、背景人声、拖长的尾音常被误报）。", ""]
        out += [f"- {x['id']}（{x['start']}s）字幕「{x['expect']}」听到「{x.get('heard', '')}」"
                + (f" 相似度 {x['match']}" if "match" in x else "")
                + ("" if x.get("first_word_ok", True) else "；首字不完整")
                + ("" if x.get("last_word_ok", True) else "；尾字被切")
                + (f"；{x['note']}" if x.get("note") else "") + (f"；请求失败 {x['error']}" if x.get("error") else "")
                for x in flagged]
        out.append("")
    g = r.get("gemini") or {}
    if g:
        out += [f"## Gemini 意见（逐条核实后再改）", f"节奏：{g.get('pace_verdict')}；钩子：{g.get('hook_ok')}；总评：{g.get('overall')}", ""]
        out += [f"- [{i.get('severity')}] {i.get('time')} {i.get('shot')} {i.get('kind')}：{i.get('what')} → {i.get('fix')}"
                for i in g.get("issues", [])]
    if r.get("gemini_error"):
        out += ["", f"Gemini 整片审核失败：{r['gemini_error']}（重跑 review）"]
    out += ["", "| 镜 | 起 | 秒 | 速度 | 景别 | 运镜 | 同框 | 台词 | 语速 |", "|---|---|---|---|---|---|---|---|---|"]
    out += [f"| {x['id']} | {x['start']} | {x['seconds']} | {x['speed']} | {x['size']}{'(过肩)' if x['ots'] else ''} | "
            f"{x['moves']} | {x['cast_in_frame']} | {'有' if x['talks'] else '—'} | {x['heard_cps'] or ''} |" for x in m["rows"]]
    return "\n".join(out)
