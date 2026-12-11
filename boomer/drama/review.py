"""Final-cut review: frames every 0.5 s (2 fps) on labelled contact sheets, pacing metrics, and per-shot listening.

`python -m boomer.drama review NAME` writes review/final_frames/*.jpg, review/final_sheet_NN.jpg (12 frames = 6 s per
sheet, each frame labelled with its time and shot), review/final_review.json and review/final_review.md. The main
agent then looks at every sheet itself and judges picture, pace and story; Gemini only transcribes each dialogue
shot's audio, and what it flags are leads to verify by ear, not verdicts.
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
FAST_CPS = 7.0         # heard speech above this is too fast to follow on one hearing (the target is ~5.8-6.5)
FAST_SUB_CPS = 8.0     # a subtitle shown for less than its length at this reading speed flashes by
PER_SHEET = 12         # 4 x 3 frames, 6 s of film per sheet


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
            "fast_shots": [x["id"] for x in rows if x["heard_cps"] and x["heard_cps"] > FAST_CPS],
            "fast_subs": [f"{a:.1f}s「{text}」{creative.chars(text) / (b - a):.1f} 字/秒" for a, b, text in edit.subtitle_events(edl)
                          if b > a and creative.chars(text) / (b - a) > FAST_SUB_CPS],
            "sizes": sorted({x["size"] for x in rows}), "ots_shots": [x["id"] for x in rows if x["ots"]],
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

# What the main agent checks on every sheet itself (the picture, pace and story are its call, not a model's)
CHECKLIST = """## 主审逐张看联系表（必做）
1. 画面：人物崩坏（脸、手、肢体）；同一角色在不同镜头外观不一致；穿帮（多余人物、文字、乱码）；字幕挡脸或压警示语；
   卡顿、静帧；跳切导致动作突变；构图和剧情不符；画面里本该动的背景（雪、烟、火、旗等，有才看）真的在动，没有定成静止贴图；背景群演、
   路人、窗内人物没有全程定格；每镜的运镜真的拍出来了（做完整、方向对）；画面抖动、闪烁、突然跳变、运动中变形、穿模（2 帧看不清的地方按每秒 4–6 帧细看，有 bug 就回片段重拍）；过肩镜头前景肩背虚化、没挡住说话人的脸；封面帧。
2. 节奏和投放逻辑：前 3 秒钩子成立；没有拖沓、没人说话的空镜头；多人同框够多；景别、机位、运镜和衔接每一处都有动机、看得出设计，不乱用也不平；有示例视频时，拍法对照示例的镜头语言（analysis/sample.json）；
   剧情链条按方向走完；因果成立：每句台词对得上画面里的动作，面板和屏幕状态按动作顺序变，数字前后一致，人物不瞬移。
3. 剧情看得懂（按 12 岁小孩的标准）：每镜 `logic` 和 `must_show` 要交代的那件事在成片里真的拍到了、留住了、2 帧/秒看得清（没拍到就回片段重拍，剪掉了就用 override 的 `keep` 保住）；
   `must_know` 每一条都在成片里交代了（台词那条在字幕里，画面那条在联系表里）；屏幕和面板上推动剧情的字读得清、数字对；结尾回应了开头的麻烦。
   以成片盲看的复述为准，不以自己读着顺为准。
4. 声音：下面逐镜听台词列出的疑点逐条核实（台词和字幕一致、首字和尾字完整）；BGM 不盖台词，音量没有突变。"""


BLIND_FINAL = """# 成片盲看材料（给不带上下文的子代理）

你是第一次在手机上刷到这条短视频的普通观众，理解水平按 12 岁小孩算。你只知道一件事：这是冰雪末日生存经营游戏《无尽冬日》的真人短剧广告。
你能看的只有两样东西，这就是观众得到的全部信息：
1. 成片联系表（下面按顺序列出，每秒 2 帧，每张 12 格 = 6 秒，每格角上标了成片时间和镜头号）：用 Read 逐张看完。
2. 字幕文件（台词和出现时间）。
不要打开项目里的任何其他文件（脚本、方案、审阅记录都不许看，也不要列目录），看了这次盲看就作废。

请回答（用中文，诚实，不要替片子圆）：
1. 用 3–6 句大白话复述故事：谁、想要什么、遇到什么麻烦、做了什么、结果怎样。
2. 让你疑惑的地方，写成片时间和镜头号：这是谁、和谁什么关系、为什么这样、刚才怎么了、东西从哪来的、台词说的和画面对不上、前后对不上、结尾和开头的麻烦有什么关系。
3. 12 岁小孩听不懂或要想一下才懂的台词，写原因（成语、书面语、谐音、网络梗、反话、省略太多、指代不清、术语、数字不知道指什么）。
4. 多余的台词：画面已经看得出来还要说一遍的、前面已经说过又说一遍的，写成片时间、镜头号和那句话。
5. 看懂程度 1–5 分（5 = 每一步都知道为什么）。
"""


def viewer_final(p: Project, sheets: list[Path]) -> Path:
    """review/viewer_final.md: the brief for a blind view of the cut -- only its frame sheets and subtitles."""
    srt = p.path("final", f"{p.name}.srt")
    return write(p.path("review", "viewer_final.md"), BLIND_FINAL + "\n联系表：\n" + "\n".join(f"- {s}" for s in sheets)
                 + f"\n\n字幕：{srt}\n")


def listen_shots(p: Project, video: Path, edl: dict, workers: int = 8) -> list[dict]:
    """Each dialogue shot's own stretch of the final mix, transcribed blind on its own (several clips in one Gemini
    request get mixed up) and compared with its subtitles: is every line there, the first and the last word whole?
    Leads to verify (re-transcribe that stretch, look at its speech energy), not verdicts."""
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


def run(p: Project, video: Path | None = None, listen: bool = True) -> dict:
    """The review of a final cut. The Gemini transcriptions (one per dialogue shot) are sent first and run while the
    local checks (metrics, cut and speech checks) are computed."""
    edl = read(p.path("edl.json"))
    video = video or p.path("final", f"{p.name}_{p.brief['aspect'].replace(':', 'x')}.mp4")
    timeline = _timeline(edl)
    sheets = frames_and_sheets(p, video, timeline)
    result = {"video": str(video), "sheets": [str(s) for s in sheets], "viewer": str(viewer_final(p, sheets))}
    with ThreadPoolExecutor(max_workers=1) as pool:
        heard = pool.submit(listen_shots, p, video, edl) if listen else None
        result["metrics"] = metrics(p, edl, video)
        result["cuts"] = edit.check_cuts(p, video)
        result["speech_cuts"] = edit.check_speech_cuts(p, edl)
        if heard:
            result["listen"] = heard.result()
    write(p.path("review", "final_review.json"), result)
    write(p.path("review", "final_review.md"), markdown(result))
    return result


def markdown(r: dict) -> str:
    m = r["metrics"]
    out = [f"# 成片审核 {Path(r['video']).name}", "",
           f"- 时长 {m['duration']}s / 上限 {m['limit']}s：{'OK' if m['within_limit'] else '超时'}",
           f"- 镜头 {m['shots']} 个，平均 {m['avg_shot']}s；多人同框 {m['group_shots']}",
           f"- 无台词镜头 {len(m['silent_shots'])} 个（{', '.join(m['silent_shots']) or '无'}），共 {m['silent_seconds']}s",
           f"- 听感语速中位数 {m['heard_cps_median']} 字/秒；偏慢（<4.5）：{', '.join(m['slow_shots']) or '无'}；"
           f"偏快（>{FAST_CPS:g}，听一遍跟不上）：{', '.join(m.get('fast_shots', [])) or '无'}",
           f"- 字幕一闪而过（>{FAST_SUB_CPS:g} 字/秒）：{'；'.join(m.get('fast_subs', [])) or '无'}",
           f"- 景别 {len(m['sizes'])} 种（{'、'.join(m['sizes'])}）；过肩 {len(m['ots_shots'])} 镜",
           f"- 切点：{'clean' if not r['cuts'] else '; '.join(r['cuts'])}",
           f"- 台词完整（切点不压在人声上）：{'clean' if not r.get('speech_cuts') else '; '.join(r['speech_cuts'])}",
           f"- 抽帧（每秒 2 帧）联系表：{len(r['sheets'])} 张，review/final_sheet_*.jpg（主审须逐张看完）",
           f"- 成片盲看（必做，交付前）：开一个不带上下文的新子代理，只让它读 review/viewer_final.md 并按里面的说明作答；"
           f"复述和 story、must_know 对不上的地方都要改，记进 review/blind_final.md", "",
           CHECKLIST, ""]
    heard = r.get("listen") or []
    if heard:
        flagged = [x for x in heard if x.get("error") or x.get("suspect")]
        out += [f"## 逐镜听台词（成片按镜头切出音频，不给字幕单独转写，再和字幕对比；review/final_audio/*.mp3）："
                f"{len(flagged)}/{len(heard)} 镜有疑点",
                "疑点要逐条核实：单独重转写那一段、看它的音频能量（同音字、背景人声、拖长的尾音常被误报）。", ""]
        out += [f"- {x['id']}（{x['start']}s）字幕「{x['expect']}」听到「{x.get('heard', '')}」"
                + (f" 相似度 {x['match']}" if "match" in x else "")
                + ("" if x.get("first_word_ok", True) else "；首字不完整")
                + ("" if x.get("last_word_ok", True) else "；尾字被切")
                + (f"；{x['note']}" if x.get("note") else "") + (f"；请求失败 {x['error']}" if x.get("error") else "")
                for x in flagged]
        out.append("")
    out += ["", "| 镜 | 起 | 秒 | 速度 | 景别 | 运镜 | 同框 | 台词 | 语速 |", "|---|---|---|---|---|---|---|---|---|"]
    out += [f"| {x['id']} | {x['start']} | {x['seconds']} | {x['speed']} | {x['size']}{'(过肩)' if x['ots'] else ''} | "
            f"{x['moves']} | {x['cast_in_frame']} | {'有' if x['talks'] else '—'} | {x['heard_cps'] or ''} |" for x in m["rows"]]
    return "\n".join(out)
