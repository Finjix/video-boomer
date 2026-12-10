"""Creative stages on Gemini-neon: sample/asset analysis, divergent concepts, the shot script and its revisions.

The main agent reviews every output (review/*.md) and feeds notes back through `revise`; Gemini does the
inventing, the agent does the judging.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from boomer import gemini
from boomer.common import home
from boomer.drama import media
from boomer.drama.project import ROOT, Project, read, write

PLAYBOOK = ROOT / "docs" / "drama-playbook.md"
PRIVATE_PLAYBOOK = home() / "playbook-private.md"     # team-internal learnings, kept out of the (public) repository

SYSTEM = """你是点点互动《无尽冬日》（Whiteout Survival）发行部的资深买量创意总监兼短剧编剧，专做"AI 真人剧情"买量视频：
写实真人电影质感、冰雪末日背景、喜剧夸张、强反差、强钩子，每条 ≤50 秒。你的创意要大胆、新鲜、好笑、有记忆点，
同时能被 AI 生图/生视频稳定拍出来。严格遵守下面的《创作手册》。示例视频只作结构与节奏参考，绝不照抄其桥段、场景和台词。
所有输出为严格 JSON（不要 markdown 代码块）。

《创作手册》
""" + "\n\n".join(f.read_text(encoding="utf-8") for f in (PLAYBOOK, PRIVATE_PLAYBOOK) if f.exists())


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
    """Break down the sample video (if any) and describe every asset image; the two Gemini calls run side by side."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {"sample": pool.submit(_analyze_sample, p), "assets": pool.submit(_analyze_assets, p)}
        result = {k: f.result() for k, f in jobs.items()}
    return {k: v for k, v in result.items() if v is not None}


def _analyze_sample(p: Project) -> dict | None:
    b = p.brief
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
        sample = gemini.generate([prompt, proxy], system=SYSTEM, json_out=True)
        write(p.path("analysis", "sample.json"), sample)
        return sample
    return None


def _analyze_assets(p: Project) -> dict | None:
    assets = p.assets()
    if assets:
        content = ["""下面是本次可用的素材图（多为角色三视图定妆照，也可能有场景/道具）。逐个描述，输出 JSON：
{"assets":[{"id":"素材id（原样）","kind":"character|scene|prop|other","gender":"","age":"",
 "look_en":"英文，精确的外观描述（发型、脸型、体型、服装颜色款式、配饰），供生图提示词逐字复用，40-70词",
 "look_zh":"中文外观简述（20字内，用于视频提示词指认人物，如：戴绿色青蛙毛线帽的胖男孩）",
 "vibe":"气质/喜剧潜力","voice":"适合的声音（如：憨厚男青年大嗓门）","good_for":["适合的角色类型"]}]}"""]
        for a in assets:
            content += [f"素材 id：{a['id']}", Path(a["path"])]
        described = gemini.generate(content, system=SYSTEM, json_out=True)
        write(p.path("analysis", "assets.json"), described)
        return described
    return None


# ---------------------------------------------------------------- concepts

def concepts(p: Project, n: int = 3, notes: str = "") -> dict:
    prompt = f"""{_context(p)}

请发散出 {n} 个差异明显的创意方案（不同的猎奇开场、不同的场景与反差、不同的主要指标与笑点机制、不同的主角人设和缺点），
每个都完整走完方向里的剧情链条（方向给了模板就按模板的节点走；high_place/low_place 填方向里对应的高配和低配一方，
没有这对反差就填升级前和升级后）。每个节点都要因果相接：危机的起因先拍到，失败来自开场交代的缺点，结尾回收它。输出 JSON：
{{"concepts":[{{"id":"C1","title":"内部片名","logline":"一句话故事",
 "hook":"前3秒钩子（画面+第一句台词）","indicator":"主打指标（熔炉等级/幸存者人数/身份/生存天数，可组合）及数值对比",
 "high_place":"高级去处","low_place":"荒诞低配住所（越荒诞越好但要一眼看懂）",
 "beats":[{{"beat":"链条节点","story":"1-2句"}}],
 "cast":[{{"asset":"素材id","role":"角色定位/人设"}}],
 "gags":["主要笑点"],"ending":"结尾升级宣言","why_it_works":"跑量逻辑","ai_risk":"AI 拍摄风险及规避"}}]}}"""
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
 "locations":[{"id":"L1","name":"","plate_prompt":"英文，无主要人物的场景空镜提示词（可含群演/道具/光线），用于统一场景",
   "blocking":"中文，这个地点的站位图，同场景每一镜照它：从主机位看，门窗和关键道具在画面哪一侧；每个主要角色站或坐在哪一侧、
               脸朝谁、谁比谁高多少；背景固定 2-3 个群演各在哪、各干什么。如：主机位朝里看，门在画面左后，熔炉在右后；
               胖叔站左、面朝右，主角站右、面朝左，主角比胖叔矮半头；背景右后两个住户在烤火、一个在铲雪",
   "background_motion":"中文，这个地点背景里一直在动的东西，至少 3 样，写清在画面哪一侧、怎么动、往哪个方向，
               如：右后烟囱的白烟被风吹向画左；左后营地旗子一直在抖；两个住户抬着木箱从左往右走；炉口火苗跳动、火星往上飘；
               空中细雪斜着往画右飘（参考图是静止的，Magi 只会让写到的东西动起来）"}],
 "shots":[{"id":"S01","beat":"链条节点","seconds":成片中该镜时长(1.2-5),
   "location":"L1","cast":["出场的cast id（需要保持一致的主要角色）"],
   "shot":"景别+机位（大远景/全景/中景/中近景/近景/特写/大特写；过肩/低机位仰拍/俯拍/平视），如：过肩近景（从胖叔右肩后拍主角）",
   "camera":"一个纯粹运镜：缓推/急推/拉/上摇/横摇/侧移/前拉跟拍/升/手持晃动/固定（固定须写明虚化前景和主体大动作）",
   "keyframe_prompt":"英文，首帧画面：构图、人物位置/朝向/表情/动作起点、前后景、光线；用 cast 的 name 指代人物；如需屏幕/面板文字，写明中文内容",
   "video_prompt":"中文，这几秒内发生的动作、表情变化、镜头运动；台词写成：<look_zh>用<语气>说：“台词”；无台词写明（无台词）",
   "dialogue":[{"who":"cast id 或 extra","line":"台词（≤15字）","emotion":"语气"}],
   "gen_seconds":Magi生成秒数(4-5，见下方要求),
   "music":"suspense|comedy|epic|silence（该镜头的配乐情绪）",
   "sfx":"音效建议",
   "background":"中文，这一镜机位看过去背后是什么（按机位方向，从 blocking 和 background_motion 里挑这一镜看得见的），
                 其中哪 2 样在动、怎么动、往哪个方向；近景、特写、仰拍也写清背后是哪里的什么，不能只写天空，
                 如：主角背后是左后的木屋和烟囱，烟囱白烟往画左飘，屋前住户在劈柴，斧头一起一落",
   "end_state":"中文，这一镜结束时的状态：人在哪、朝哪、手里拿着什么、衣服和道具什么状态、刚发生了什么（下一镜的首帧要接得上）",
   "acting":"中文，表演节拍：这几秒里说话人和反应者的表情如何变化，分 2-3 拍写，具体到眉、眼、嘴、头、肩、手，
             如：胖叔先斜眼挑眉→说到“真讲究”嘴角一撇、鼻孔哼气、下巴一抬→说完憋笑抖肚子；主角眼角抽动、咬牙假笑"}],
 "cover":{"title":"封面大字（≤10字，强冲突/强悬念）","subtitle":"副标题（可空，≤12字）",
          "prompt":"英文，封面画面（主角+冲突+高低配反差，留出上方或中部大字区域），并写明大字内容与样式"},
 "review_notes":"你对本脚本风险点的自检"}
要求（买量投放逻辑，按手册「节奏」一节）：
- 时长：剧情需要多长就多长，绝不凑时长；所有 seconds 之和 = total_seconds ≤ {max_seconds} 秒（成片还会整体 1.1 倍速）。
  shots 10-16 个，平均每镜 2-2.5 秒；seconds 按“台词按快语速说完 + 关键动作”估算（每秒约 5-6 字），不留空拍。
- 人物要说话：无台词镜头最多 2 个（如数值面板特写、升级爽点），且每个 ≤2 秒；其余镜头都有台词，冲突靠一句接一句的对话推进。
- 多人同框：至少 40% 的镜头是 2-3 个主要角色同框（双人中景、过肩、三人全景、一人说一人反应），冲突、嘲讽、查验、
  安排住所这类互动戏优先同框拍；同框镜头的 cast 列出全部在画面里的角色，keyframe_prompt 写清每个人的站位、朝向和动作。
  同框镜头里可以一问一答（同一镜最多 2 句、两人各一句，合计 ≤24 字），dialogue 按说话顺序写，video_prompt 写清谁先说谁后说。
- 前 3 秒必须是钩子；第 15 秒前出现查验数值面板；结尾必须有升级宣言；全片台词里至少有一句说出游戏名「无尽冬日」，
  放在哪一镜都行，要自然融进台词（如升级宣言里），不用单独加口号镜头；台词约 14-20 句。
- 台词要大白话、直接：像普通人吵架一样说，观众听一遍就懂；查验指标直接说出来（如“一个都没有？要三百人才能进！”），
  不用成语、书面语和绕弯子的俏皮话（如“光杆司令”“敞亮通风”“欺人太甚”）。acting 里引用的台词片段必须与 dialogue 一字不差。
- gen_seconds：台词合计 ≤16 字用 4，≤24 字用 5（Magi 会把台词铺满生成时长，生成越长说得越慢）。
- 同一地点连续的镜头会合成一次 Magi 生成（按时间硬切，只有第一镜有首帧），所以每镜的 video_prompt 都要单独写清：
  本镜景别和机位、谁在画面哪一侧、朝向、手里拿什么，不能写“同上”“接上一镜”。
- 镜头语言（手册第四节）：至少用 4 种景别，相邻两镜不能同景别、同机位。两人对话至少一组过肩正反打（keyframe_prompt 写清
  前景是谁的肩背、虚化、占画面一侧约 20%，焦点在对面说话人脸上；守 180° 轴线，左右关系不变）。每镜只写一个运镜，全片至少用
  到 4 种运镜（推/拉/摇/移/跟/升/手持），固定镜头不超过 3 个。施压或炫耀方用低机位仰拍，受辱方用俯拍。开头前 3 秒是
  “环境或动作 → 情绪近景急推”。
- 空间调度与衔接（手册第四节「空间调度」）：每个地点写 blocking，同场景每一镜的 keyframe_prompt 都照它摆位，反打时
  左右关系不变；每镜写 end_state，下一镜首帧接着它（手里的道具、衣服状态、已经倒下的人、已经亮起的面板都接上），
  上一镜已经发生的事不再重演。手里拿什么写进每一镜的画面里，不写进人设。人物出场时已经在画面里，不从画外跳进来；
  需要出场的人前面先在背景露一下。不拍走路、起身、转身离开的过程，说完就切到下一个地方。每次被刺激（被拒、被嘲、
  看到面板）后面接一镜被刺激者约 1 秒的反应近景。全景、大远景只用来交代空间，≤2 秒且画面里必须有动作；大特写只给
  情绪最高点那一句，≤1.5 秒。推搡、抢东西这类肢体冲突，在接触前切一刀，接手部或脸的特写，不拍完整的拉扯过程。
- 背景动态（手册第六节「动态环境」）：Magi 按静止的首帧生成，背景只会动提示词里写到的东西，没写就像一张照片。
  每个地点写 background_motion（至少 3 样一直在动的东西：烟、火、旗、布帘、群演、飘雪、蒸汽、晃动的灯），每镜写 background
  （这一镜背后看得见什么、哪 2 样在动、怎么动），反打时背景换成对面那一侧的东西。机位不动的镜头前景或背景至少有一样在大幅度动。
- 逻辑（手册「逻辑」一节）：每句台词都是对画面里正在发生的事的反应（喊“别掀锅”时画面里有人在掀锅，喊“快进来”时人在门外）；
  危机的起因先拍到；面板和屏幕状态按动作顺序变（资源放进去，进度才满，才显示升级）；失败来自开场交代的主角缺点，
  结尾回收同一个缺点或道具；第二次危机在台词里说清为什么刚升的等级不够；数字前后一致；道具先出现再使用；人物不瞬移。
  在 review_notes 里写一份逻辑链：每镜一句“因为…所以…”。
- 表演（手册「表演」一节）：每镜都写 acting，表情要随台词实时变化、有起有落，不能一个表情从头摆到尾；
  反应者也要有明确的反应（翻白眼、憋笑、倒吸气、瞳孔放大、嘴角抽动）；用短剧演员那种略夸张的喜剧表演，
  说话带手势和头肩动作。不写“表情僵硬/面无表情”以外的抽象词（如“很生气”），要写成具体的五官动作。"""


GAME_NAME = "无尽冬日"     # every cut says the game name at least once, in any line


def chars(line: str) -> int:
    """Spoken characters of a line (punctuation and spaces do not count)."""
    return len(re.sub(r"[\s，。！？、；：,.!?;:~…“”\"'《》（）()【】-]", "", line))


def _script_limit(p: Project) -> int:
    """Script seconds allowed: 2 s under the limit, room for the cover frame, the end hold and generation slack."""
    return int(p.brief["max_seconds"] - 2)


def script(p: Project, concept_id: str | None = None, notes: str = "") -> dict:
    data = read(p.path("concepts.json"), {"concepts": []})
    chosen = next((c for c in data["concepts"] if c.get("id") == concept_id), None) if concept_id else None
    prompt = _context(p) + "\n\n"
    if chosen:
        prompt += "【选定方案】\n" + json.dumps(chosen, ensure_ascii=False, indent=1) + "\n\n"
    if notes:
        prompt += "【主审意见，务必落实】\n" + notes + "\n\n"
    prompt += SCRIPT_SPEC.replace("{max_seconds}", str(_script_limit(p)))
    out = gemini.generate(prompt, system=SYSTEM, json_out=True, temperature=0.9)
    p.save_script(out, note=f"from concept {concept_id}")
    return out


def revise(p: Project, notes: str) -> dict:
    current = p.script()
    current.pop("_note", None)
    prompt = (_context(p, with_sample=False) + "\n\n【当前脚本】\n" + json.dumps(current, ensure_ascii=False, indent=1)
              + "\n\n【主审修改意见，逐条落实；未提到的部分保持不变】\n" + notes + "\n\n"
              + "输出修改后的完整脚本，结构与当前脚本相同。\n" + SCRIPT_SPEC.replace("{max_seconds}", str(_script_limit(p))))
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
        if sum(chars(d.get("line", "")) for d in shot.get("dialogue", [])) > 24:
            problems.append(f"{sid}: more than 24 chars of lines in one shot")
        for d in shot.get("dialogue", []):
            if chars(d.get("line", "")) > 15:
                problems.append(f"{sid}: line longer than 15 chars: {d['line']}")
        if not 4 <= int(shot.get("gen_seconds", 5)) <= 12:
            problems.append(f"{sid}: gen_seconds {shot.get('gen_seconds')} outside 4-12")
        if shot.get("mode", "frames") not in ("frames", "reference"):
            problems.append(f"{sid}: unknown mode {shot.get('mode')}")
        elif shot.get("mode") == "reference":
            problems.append(f"{sid}: mode reference takes it out of its clip group (generated alone from the character "
                            f"sheets; costumes drift) -- keep it only if first-frame mode kept failing for this shot")
    limit = _script_limit(p)
    if total > limit:
        problems.append(f"total {total:.1f}s exceeds {limit}s")
    shots = s.get("shots", [])
    silent = [x["id"] for x in shots if not x.get("dialogue")]
    if len(silent) > 2:
        problems.append(f"{len(silent)} shots without lines ({', '.join(silent)}); at most 2")
    for x in shots:
        if not x.get("dialogue") and float(x.get("seconds", 0)) > 2.2:
            problems.append(f"{x['id']}: silent shot of {x['seconds']}s; keep it under 2.2s")
        n = sum(chars(d.get("line", "")) for d in x.get("dialogue", []))
        if n and n / float(x.get("seconds", 1) or 1) < 3.0:
            problems.append(f"{x['id']}: {n} chars over {x.get('seconds')}s plans slow speech; shorten the shot")
        if len(x.get("dialogue", [])) > 1 and len(set(x.get("cast", []))) < 2:
            problems.append(f"{x['id']}: several lines but only one person in frame")
    problems += camera_problems(shots)
    problems += staging_problems(s)
    problems += quote_problems(shots)
    from boomer.drama import render          # render imports this module
    problems += render.group_problems(s)
    group = [x for x in shots if len(set(x.get("cast", []))) >= 2]
    if shots and len(group) < 0.4 * len(shots):
        problems.append(f"only {len(group)}/{len(shots)} shots have two or more characters in frame; want 40%+")
    if shots and not any(GAME_NAME in d.get("line", "") for x in shots for d in x.get("dialogue", [])):
        problems.append(f"no line says the game name 「{GAME_NAME}」; work it into one line")
    banned = ("最强", "第一", "顶级", "最好")
    for shot in s.get("shots", []):
        for d in shot.get("dialogue", []):
            if any(w in d.get("line", "") for w in banned):
                problems.append(f"{shot['id']}: absolute wording in line {d['line']}")
    problems += variant_problems(p)
    return problems


def variant_problems(p: Project) -> list[str]:
    """An aspect variant (`variant` command) keeps the source film's story: same shots, places, cast, lines and
    timing. Only the framing fields (keyframe_prompt, video_prompt, blocking, camera...) may change."""
    source = p.path("source_script.json")
    if not p.brief.get("variant_of") or not source.exists():
        return []
    def story(x: dict) -> tuple:
        return (x.get("id"), x.get("location"), tuple(x.get("cast", [])), float(x.get("seconds", 0)),
                tuple((d.get("who"), d.get("line")) for d in x.get("dialogue", [])))
    old, new = [story(x) for x in read(source)["shots"]], [story(x) for x in p.script()["shots"]]
    if [x[0] for x in old] != [x[0] for x in new]:
        return [f"variant of {p.brief['variant_of']}: shots differ from the source ({[x[0] for x in old]})"]
    return [f"{a[0]}: variant changed the story (location/cast/seconds/lines); source has {a[1:]}"
            for a, b in zip(old, new) if a != b]


QUOTED = re.compile(r"[“「‘\"]([^”」’\"]{2,40})[”」’\"]")
SCREEN_WORDS = ("显示", "写着", "屏幕", "面板", "字样", "标着", "牌", "字幕", "弹出", "数字")


def spoken(text: str) -> str:
    return re.sub(r"[\s，。！？、；：,.!?;:~…“”\"'‘’《》（）()【】「」-]", "", text)


def quote_problems(shots: list[dict]) -> list[str]:
    """The Magi prompt carries the lines only inside video_prompt (and acting), so every line must be quoted there word
    for word, and nothing else may be quoted as speech: an old line left in after an edit gets spoken (S08 kept
    saying 365). Quotes right after screen words (显示/面板/牌...) are screen text and pass."""
    problems = []
    for x in shots:
        lines = [spoken(d.get("line", "")) for d in x.get("dialogue", []) if spoken(d.get("line", ""))]
        prompt = spoken(x.get("video_prompt", ""))
        for d in x.get("dialogue", []):
            if spoken(d.get("line", "")) and spoken(d["line"]) not in prompt:
                problems.append(f"{x['id']}: video_prompt does not quote the line “{d['line']}” word for word "
                                f"(Magi only speaks what the prompt says)")
        for field in ("video_prompt", "acting"):
            text = x.get(field, "")
            for m in QUOTED.finditer(text):
                said = spoken(m.group(1))
                if not said or any(said in line for line in lines) or any(w in text[max(0, m.start() - 8):m.start()]
                                                                         for w in SCREEN_WORDS):
                    continue
                problems.append(f"{x['id']}: {field} quotes “{m.group(1)}”, which is not in its dialogue -- an old "
                                f"line? Magi speaks quoted lines (ignore if it is screen text)")
    return problems


# ---------------------------------------------------------------- aspect variants

# What a variant may change: the framing. Everything else (story, order, places, cast, lines, timing, music, cover
# title) comes from the source script untouched, so `reframe` cannot change the story whatever Gemini returns.
FRAMING = {"shots": ("shot", "camera", "keyframe_prompt", "video_prompt", "background", "end_state"),
           "locations": ("plate_prompt", "blocking", "background_motion"),
           "cover": ("prompt",)}
ASPECT_RULES = {
    "9:16": """竖版 9:16 构图规则：
- 字幕在画面 y≈1530–1610（共 1920），警示语在 y≈1818–1894；所有人脸和关键道具放在画面中段，上方 15% 和下方四分之一不放脸和关键道具。
- 每条 keyframe_prompt 写清每个人在画面上/中/下哪一段、谁在前景谁在后景；同框镜头用前后景深和上下错落叠放，不要左右排成一排（竖版左右放不下）。
- 横版的双人中景、三人全景，竖版改成前后景错开的中近景，或者过肩（前景肩背占画面下侧或一侧）。
- 屏幕、平板这类手持道具画成高举在脸旁，video_prompt 写“全程保持这个高度”，否则推镜会把它推进字幕区。
- 竖版里「升」镜和低机位常拍成全身仰拍、裆部入画：改成缓推，从腰以上开始。
- 宽景只用来交代空间：竖版的全景改成纵深构图（近处人物、远处建筑叠在画面上下）。""",
    "16:9": """横版 16:9 构图规则：
- 字幕底边在 y≈894（共 1080），警示语在 y≈982–1058；人脸和关键道具不要压在画面下方四分之一。
- 人物左右排开：先定全片的左右地理和轴线（谁在左、谁在右），每镜照它摆，守 180° 轴线；竖版里上下叠放、前后错开的人改成左右或斜向错开。
- 同框镜头用双人中景、三人全景、过肩正反打（前景肩背占画面一侧约 20%）；横版能装下更多环境，背景要写清左右两侧各有什么在动。
- 竖版里高举在脸旁的屏幕、道具，横版放回胸前或桌面高度即可。""",
}


def reframe(p: Project, notes: str = "") -> dict:
    """Re-stage an aspect variant (`variant` command) for its own aspect: Gemini rewrites only the FRAMING fields of
    the current script; the rest of the script is kept as it is, field by field."""
    b = p.brief
    if not b.get("variant_of"):
        raise SystemExit(f"{p.name} is not an aspect variant (see the `variant` command)")
    current = p.script()
    current.pop("_note", None)
    old_aspect = "16:9" if b["aspect"] == "9:16" else "9:16"
    want = {k: {"id": "原样", **{f: "" for f in FRAMING[k]}} for k in ("locations", "shots")}
    prompt = (_brief_text(p) + f"\n\n这条片已经按 {old_aspect} 定稿（下面的脚本），现在要用 {b['aspect']} 画幅重新拍同一条片："
              "剧情、镜头顺序、地点、人物、台词、每镜时长、配乐全部不变，只按新画幅重新安排构图、站位、景别和运镜。\n\n"
              + ASPECT_RULES[b["aspect"]]
              + "\n\n要求：\n- video_prompt 里的台词（引号里的话）、说话人和说话顺序一字不改，只改其中的景别、机位、站位、画面位置和运镜描述。"
              "\n- keyframe_prompt 用英文，写清新画幅里每个人的位置、朝向、前后景和动作起点；人物外观照旧，用 cast 的 name 指代。"
              "\n- end_state 只改其中的画面位置描述，发生了什么、手里拿着什么不变。"
              "\n- 镜头语言照手册：相邻两镜换景别或机位，过肩正反打守轴线，每镜一个运镜，运镜要有动机。"
              + (f"\n\n【主审意见，务必落实】\n{notes}" if notes else "")
              + "\n\n【当前脚本】\n" + json.dumps(current, ensure_ascii=False, indent=1)
              + "\n\n只输出要改的构图字段，每个地点和每个镜头都要给出，id 原样："
              + json.dumps({"locations": [want["locations"]], "shots": [want["shots"]], "cover": {"prompt": ""}},
                           ensure_ascii=False))
    out = gemini.generate(prompt, system=SYSTEM, json_out=True, temperature=0.5)
    merged = merge_framing(current, out)
    p.save_script(merged, note=f"reframed for {b['aspect']}")
    return merged


def merge_framing(script: dict, framing: dict) -> dict:
    """The script with the FRAMING fields that `framing` gives (by id) put in; nothing else changes."""
    out = json.loads(json.dumps(script))
    for part in ("shots", "locations"):
        given = {x.get("id"): x for x in framing.get(part, []) if isinstance(x, dict)}
        for row in out.get(part, []):
            new = given.get(row.get("id"), {})
            for field in FRAMING[part]:
                if isinstance(new.get(field), str) and new[field].strip():
                    row[field] = new[field].strip()
    cover = framing.get("cover") or {}
    if isinstance(cover, dict) and isinstance(cover.get("prompt"), str) and cover["prompt"].strip():
        out.setdefault("cover", {})["prompt"] = cover["prompt"].strip()
    return out


SIZES = ("大远景", "中全景", "中近景", "大特写", "远景", "全景", "中景", "近景", "特写")
MOVES = {"推": "推", "拉": "拉", "摇": "摇", "移": "移", "跟": "跟", "升": "升", "降": "升", "手持": "手持", "环绕": "环绕", "甩": "摇"}


def shot_size(shot: dict) -> str:
    text = shot.get("shot", "")
    return next((k for k in SIZES if k in text), "?")


def camera_moves(shot: dict) -> set:
    text = shot.get("camera", "")
    return {v for k, v in MOVES.items() if k in text}


def camera_problems(shots: list[dict]) -> list[str]:
    """Shot-size variety, no two neighbours alike, over-the-shoulder coverage and camera-move variety."""
    problems = []
    sizes = [shot_size(x) for x in shots]
    if len(set(sizes) - {"?"}) < 4:
        problems.append(f"only {len(set(sizes) - {'?'})} shot sizes used ({', '.join(sorted(set(sizes)))}); want 4+")
    for a, b, sa, sb in zip(shots, shots[1:], sizes, sizes[1:]):
        ots_a, ots_b = "过肩" in a.get("shot", ""), "过肩" in b.get("shot", "")
        # an OTS pair (shot/reverse) is two angles even at one size
        if sa == sb and not ots_a and not ots_b and camera_moves(a) == camera_moves(b):
            problems.append(f"{a['id']}→{b['id']}: same size ({sa}) and same camera; change size or angle")
    two_talk = [x for x in shots if len({d.get("who") for d in x.get("dialogue", [])}) > 1
                or len(set(x.get("cast", []))) >= 2 and x.get("dialogue")]
    ots = [x for x in shots if "过肩" in x.get("shot", "")]
    if two_talk and len(ots) < 2:
        problems.append(f"{len(ots)} over-the-shoulder shots; want at least one shot/reverse pair (2)")
    moves = set().union(*[camera_moves(x) for x in shots]) if shots else set()
    if len(moves) < 4:
        problems.append(f"camera moves used: {', '.join(sorted(moves)) or 'none'}; want 4+ kinds")
    static = [x["id"] for x in shots if not camera_moves(x)]
    if len(static) > 3:
        problems.append(f"{len(static)} shots without a camera move ({', '.join(static)}); at most 3")
    return problems


def staging_problems(s: dict) -> list[str]:
    """Blocking for every location with group shots, an end state per shot, and length caps on the widest and closest sizes."""
    problems, shots = [], s.get("shots", [])
    group_locs = {x.get("location") for x in shots if len(set(x.get("cast", []))) >= 2}
    for loc in s.get("locations", []):
        if loc.get("id") in group_locs and not loc.get("blocking"):
            problems.append(f"location {loc['id']}: group shots but no blocking (who stands where, facing whom)")
    missing = [x.get("id") for x in shots if not x.get("end_state")]
    if missing:
        problems.append(f"{len(missing)} shots without end_state ({', '.join(missing)})")
    problems += background_problems(s)
    for x in shots:
        size, sec = shot_size(x), float(x.get("seconds", 0))
        if size == "大特写" and sec > 1.5:
            problems.append(f"{x['id']}: 大特写 for {sec}s; keep it to 1.5s")
        if size in ("大远景", "远景", "全景") and not x.get("dialogue") and sec > 2:
            problems.append(f"{x['id']}: silent {size} for {sec}s; a space-setting wide shot is 2s at most")
    return problems


def background_problems(s: dict) -> list[str]:
    """Every location says what keeps moving behind the action, every shot what moves behind it: Magi animates a
    still first frame and leaves unnamed background elements frozen."""
    problems, shots = [], s.get("shots", [])
    used = {x.get("location") for x in shots}
    for loc in s.get("locations", []):
        if loc.get("id") in used and not loc.get("background_motion"):
            problems.append(f"location {loc['id']}: no background_motion (what keeps moving behind the action)")
    missing = [x.get("id") for x in shots if not x.get("background")]
    if missing:
        problems.append(f"{len(missing)} shots without background ({', '.join(missing)})")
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
