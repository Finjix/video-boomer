"""Creative stages on Gemini-neon: sample/asset analysis, divergent concepts, the shot script and its revisions.

The main agent reviews every output (review/*.md) and feeds notes back through `revise`; Gemini does the
inventing, the agent does the judging.
"""
from __future__ import annotations

import json
from pathlib import Path

from boomer import gemini
from boomer.drama import media
from boomer.drama.project import ROOT, Project, read, write

PLAYBOOK = ROOT / "docs" / "drama-playbook.md"

SYSTEM = """你是点点互动《无尽冬日》（Whiteout Survival）发行部的资深买量创意总监兼短剧编剧，专做"AI 真人剧情"买量视频：
写实真人电影质感、冰雪末日背景、喜剧夸张、强反差、强钩子，每条 ≤60 秒。你的创意要大胆、新鲜、好笑、有记忆点，
同时能被 AI 生图/生视频稳定拍出来。严格遵守下面的《创作手册》。示例视频只作结构与节奏参考，绝不照抄其桥段、场景和台词。
所有输出为严格 JSON（不要 markdown 代码块）。

《创作手册》
""" + (PLAYBOOK.read_text(encoding="utf-8") if PLAYBOOK.exists() else "")


def _brief_text(p: Project) -> str:
    b = p.brief
    parts = [f"【方向/框架】\n{b['direction']}",
             f"【画幅】{b['aspect']}（{'横版' if b['aspect'] == '16:9' else '竖版'}）  【成片时长上限】{b['max_seconds']} 秒"]
    if b.get("sample_script"):
        parts.append(f"【示例脚本（仅参考，不得照抄）】\n{b['sample_script']}")
    if b.get("notes"):
        parts.append(f"【补充要求】\n{b['notes']}")
    return "\n\n".join(parts)


def _context(p: Project, with_sample: bool = True) -> str:
    out = [_brief_text(p)]
    assets = read(p.path("analysis", "assets.json"), {})
    if assets:
        out.append("【可用素材（按需选用，不必全用）】\n" + json.dumps(assets.get("assets", []), ensure_ascii=False, indent=1))
    sample = read(p.path("analysis", "sample.json"), {})
    if with_sample and sample:
        keep = {k: sample.get(k) for k in ("beats", "techniques", "pacing", "audio", "what_to_learn", "do_not_copy")}
        out.append("【示例视频拆解（只学方法，do_not_copy 中的内容禁止出现）】\n" + json.dumps(keep, ensure_ascii=False, indent=1))
    return "\n\n".join(out)


# ---------------------------------------------------------------- analysis

def analyze(p: Project) -> dict:
    """Break down the sample video (if any) and describe every asset image."""
    b = p.brief
    result = {}
    if b.get("sample_video"):
        proxy = media.proxy(Path(b["sample_video"]), p.path("analysis", "sample_360.mp4"))
        prompt = """拆解这条《无尽冬日》AI 真人剧情买量视频，输出 JSON：
{"shots":[{"start":秒,"end":秒,"shot_size":"景别","visual":"画面","dialogue":"说话人：台词","audio":"音效/BGM"}],
 "beats":[{"beat":"节拍名","time":"起止","what":"发生了什么","function":"在买量上的作用"}],
 "techniques":["让它好看/好笑/跑量的具体手法"],
 "pacing":"镜头数、平均镜头时长、节奏变化",
 "audio":"同期声/BGM/音效的用法",
 "subtitle_style":"字幕样式（位置、字号相对画高、颜色描边、字数）",
 "what_to_learn":["值得学习的抽象方法（不含具体桥段）"],
 "do_not_copy":["这条视频特有的桥段、场景、道具、台词梗，新创意必须避开"],
 "weaknesses":["可改进处"]}"""
        if b.get("sample_script"):
            prompt += "\n\n配套脚本：\n" + b["sample_script"]
        result["sample"] = gemini.generate([prompt, proxy], system=SYSTEM, json_out=True)
        write(p.path("analysis", "sample.json"), result["sample"])
    assets = p.assets()
    if assets:
        content = ["""下面是本次可用的素材图（多为角色三视图定妆照，也可能有场景/道具）。逐个描述，输出 JSON：
{"assets":[{"id":"素材id（原样）","kind":"character|scene|prop|other","gender":"","age":"",
 "look_en":"英文，精确的外观描述（发型、脸型、体型、服装颜色款式、配饰），供生图提示词逐字复用，40-70词",
 "look_zh":"中文外观简述（20字内，用于视频提示词指认人物，如：戴绿色青蛙毛线帽的胖男孩）",
 "vibe":"气质/喜剧潜力","voice":"适合的声音（如：憨厚男青年大嗓门）","good_for":["适合的角色类型"]}]}"""]
        for a in assets:
            content += [f"素材 id：{a['id']}", Path(a["path"])]
        result["assets"] = gemini.generate(content, system=SYSTEM, json_out=True)
        write(p.path("analysis", "assets.json"), result["assets"])
    return result


# ---------------------------------------------------------------- concepts

def concepts(p: Project, n: int = 3, notes: str = "") -> dict:
    prompt = f"""{_context(p)}

请发散出 {n} 个差异明显的创意方案（不同的高级去处、不同的荒诞低配住所、不同的主要指标与笑点机制、不同的主角人设），
每个都完整走完方向里的剧情链条。输出 JSON：
{{"concepts":[{{"id":"C1","title":"内部片名","logline":"一句话故事",
 "hook":"前3秒钩子（画面+第一句台词）","indicator":"主打指标（熔炉等级/幸存者人数/身份/生存天数，可组合）及数值对比",
 "high_place":"高级去处","low_place":"荒诞低配住所（越荒诞越好但要一眼看懂）",
 "beats":[{{"beat":"链条节点","story":"1-2句"}}],
 "cast":[{{"asset":"素材id","role":"角色定位/人设"}}],
 "gags":["主要笑点"],"ending":"结尾升级宣言与口号","why_it_works":"跑量逻辑","ai_risk":"AI 拍摄风险及规避"}}]}}"""
    if notes:
        prompt += "\n\n【审阅意见，务必采纳】\n" + notes
    out = gemini.generate(prompt, system=SYSTEM, json_out=True, temperature=1.0)
    write(p.path("concepts.json"), out)
    write(p.path("concepts.md"), concepts_markdown(out))
    return out


def concepts_markdown(value: dict) -> str:
    lines = []
    for c in value.get("concepts", []):
        lines += [f"## {c.get('id')} {c.get('title')}", f"**一句话**：{c.get('logline')}", f"**钩子**：{c.get('hook')}",
                  f"**指标**：{c.get('indicator')}", f"**高级去处 / 低配住所**：{c.get('high_place')} / {c.get('low_place')}"]
        lines += [f"- {b.get('beat')}：{b.get('story')}" for b in c.get("beats", [])]
        lines += [f"**角色**：" + "；".join(f"{x.get('asset')}={x.get('role')}" for x in c.get("cast", [])),
                  f"**笑点**：" + "；".join(c.get("gags", [])), f"**结尾**：{c.get('ending')}",
                  f"**跑量逻辑**：{c.get('why_it_works')}", f"**AI 风险**：{c.get('ai_risk')}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- script

SCRIPT_SPEC = """输出完整分镜脚本 JSON（严格按此结构）：
{"title":"","logline":"","total_seconds":成片秒数,
 "style":"英文，全片统一视觉风格与光线描述（每张关键帧都会逐字前置），如 photorealistic live-action cinematic film still ...",
 "cast":[{"id":"英文小写短id","asset":"素材id（必须来自可用素材）","name":"中文角色名","persona":"人设",
          "look_en":"英文外观（直接复用素材描述，不得改写服装）","look_zh":"中文外观指认短语","voice":"声音特点"}],
 "locations":[{"id":"L1","name":"","plate_prompt":"英文，无主要人物的场景空镜提示词（可含群演/道具/光线），用于统一场景"}],
 "shots":[{"id":"S01","beat":"链条节点","seconds":成片中该镜时长(1.2-5),
   "location":"L1","cast":["出场的cast id（需要保持一致的主要角色）"],
   "shot":"景别","camera":"运镜",
   "keyframe_prompt":"英文，首帧画面：构图、人物位置/朝向/表情/动作起点、前后景、光线；用 cast 的 name 指代人物；如需屏幕/面板文字，写明中文内容",
   "video_prompt":"中文，这几秒内发生的动作、表情变化、镜头运动；台词写成：<look_zh>用<语气>说：“台词”；无台词写明（无台词）",
   "dialogue":[{"who":"cast id 或 extra","line":"台词（≤15字）","emotion":"语气"}],
   "gen_seconds":Magi生成秒数(4-8，见手册),
   "mode":"frames（默认，首帧生成）或 reference（参考图多镜头，仅用于一问一答的对话戏）",
   "music":"suspense|comedy|epic|silence（该镜头的配乐情绪）",
   "sfx":"音效建议"}],
 "cover":{"title":"封面大字（≤10字，强冲突/强悬念）","subtitle":"副标题（可空，≤12字）",
          "prompt":"英文，封面画面（主角+冲突+高低配反差，留出上方或中部大字区域），并写明大字内容与样式"},
 "review_notes":"你对本脚本风险点的自检"}
要求：shots 14-22 个；所有 seconds 之和 = total_seconds，且在 45 到 {max_seconds} 秒之间；前 3 秒必须是钩子；
第 20 秒前出现查验数值面板；结尾必须有升级宣言与带「无尽冬日」的口号；台词总量适中（约 15-22 句）。"""


def script(p: Project, concept_id: str | None = None, notes: str = "") -> dict:
    data = read(p.path("concepts.json"), {"concepts": []})
    chosen = next((c for c in data["concepts"] if c.get("id") == concept_id), None) if concept_id else None
    prompt = _context(p) + "\n\n"
    if chosen:
        prompt += "【选定方案】\n" + json.dumps(chosen, ensure_ascii=False, indent=1) + "\n\n"
    if notes:
        prompt += "【主审意见，务必落实】\n" + notes + "\n\n"
    prompt += SCRIPT_SPEC.replace("{max_seconds}", str(p.brief["max_seconds"] - 2))
    out = gemini.generate(prompt, system=SYSTEM, json_out=True, temperature=0.9)
    p.save_script(out, note=f"from concept {concept_id}")
    return out


def revise(p: Project, notes: str) -> dict:
    current = p.script()
    current.pop("_note", None)
    prompt = (_context(p, with_sample=False) + "\n\n【当前脚本】\n" + json.dumps(current, ensure_ascii=False, indent=1)
              + "\n\n【主审修改意见，逐条落实；未提到的部分保持不变】\n" + notes + "\n\n"
              + "输出修改后的完整脚本，结构与当前脚本相同。\n" + SCRIPT_SPEC.replace("{max_seconds}", str(p.brief["max_seconds"] - 2)))
    out = gemini.generate(prompt, system=SYSTEM, json_out=True, temperature=0.7)
    p.save_script(out, note="revised")
    return out


# ---------------------------------------------------------------- checks

def check(p: Project) -> list[str]:
    """Mechanical checks the reviewer should not have to do by eye."""
    s, problems = p.script(), []
    asset_ids = {a["id"] for a in p.assets()}
    cast = {c["id"]: c for c in s.get("cast", [])}
    locations = {l["id"] for l in s.get("locations", [])}
    for c in cast.values():
        if c.get("asset") not in asset_ids:
            problems.append(f"cast {c['id']}: asset {c.get('asset')!r} not in the brief")
    total = 0.0
    ids = set()
    for shot in s.get("shots", []):
        sid = shot.get("id")
        if sid in ids:
            problems.append(f"{sid}: duplicate shot id")
        ids.add(sid)
        total += float(shot.get("seconds", 0))
        if shot.get("location") not in locations:
            problems.append(f"{sid}: unknown location {shot.get('location')}")
        for who in shot.get("cast", []):
            if who not in cast:
                problems.append(f"{sid}: unknown cast {who}")
        for d in shot.get("dialogue", []):
            if len(d.get("line", "")) > 16:
                problems.append(f"{sid}: line longer than 15 chars: {d['line']}")
        if not 4 <= int(shot.get("gen_seconds", 5)) <= 12:
            problems.append(f"{sid}: gen_seconds {shot.get('gen_seconds')} outside 4-12")
        if shot.get("mode", "frames") not in ("frames", "reference"):
            problems.append(f"{sid}: unknown mode {shot.get('mode')}")
    limit = p.brief["max_seconds"]
    if total > limit - 1:
        problems.append(f"total {total:.1f}s exceeds {limit - 1}s")
    if total < 30:
        problems.append(f"total {total:.1f}s looks too short")
    banned = ("最强", "第一", "顶级", "最好")
    for shot in s.get("shots", []):
        for d in shot.get("dialogue", []):
            if any(w in d.get("line", "") for w in banned):
                problems.append(f"{shot['id']}: absolute wording in line {d['line']}")
    return problems


def script_markdown(s: dict) -> str:
    """Readable table of the script for review."""
    rows = [f"# {s.get('title')}（{s.get('total_seconds')}s）", s.get("logline", ""), "",
            "| 镜 | 秒 | 节拍 | 景别/运镜 | 画面 | 台词 | 生成 | 配乐 |", "|---|---|---|---|---|---|---|---|"]
    for sh in s.get("shots", []):
        lines = " / ".join(f"{d.get('who')}：{d.get('line')}" for d in sh.get("dialogue", []))
        rows.append(f"| {sh.get('id')} | {sh.get('seconds')} | {sh.get('beat')} | {sh.get('shot')}/{sh.get('camera')} | "
                    f"{sh.get('video_prompt', '').replace('|', '/')} | {lines} | {sh.get('mode', 'frames')} {sh.get('gen_seconds')}s | {sh.get('music')} |")
    c = s.get("cover", {})
    rows += ["", f"**封面**：{c.get('title')} / {c.get('subtitle')}", "", f"**自检**：{s.get('review_notes')}"]
    return "\n".join(rows)
