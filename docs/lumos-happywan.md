# Lumos HappyWan 视频接口（探测结果，2026-12-10）

来源：读取 `legil/video-ai/image-to-video`、`video-to-video` 页面 JS 里的 HappyWan 表单配置，再用已登录的无头浏览器驱动页面，点击「创建视频」时拦截提交请求（不发出），确认请求体和 `lumos_api.lumos.submit_happywan_*` 发的一致；随后用真实生成测了 10 条（下面“实测”）。2026-12-10 起流水线从 Magi-2 换成 HappyWan，Magi-2 的接口仍留在 `lumos-api` 里。

## 认证

- 飞书扫码登录后得到长期 Cookie `lumos_refresh_token`（共用包 [lumos-api](https://github.com/Finjix/lumos-api) 的 `lumos_api/login.py`，DPAPI 加密存于 `%USERPROFILE%\.lumos-api\credentials.json`；换到的 access token 也存在那里供所有进程共用）。登录二维码约每分钟换一次。
- `POST https://lumos.diandian.info/marauders-map/lumos-auth/refresh`（带 Cookie）→ `data.lumos_access_token`，约 30 分钟有效。
- 业务请求：`Authorization: LumosBearer <access_token>`，基址 `https://lumos.diandian.info/legil/server`，回复 `{"code":0,"data":...}`。

## 上传素材（与 video-reskin 相同）

1. `POST /input-media-url` `{"file_name","generation_type"}` → `media_id, media_path, media_url(签名 PUT 地址), content_type`；`generation_type` 用对应页面类型（`image-to-video` / `video-to-video`）
2. `PUT media_url` 上传文件字节
3. `POST /upload-callback`（multipart，`file_id=<media_id>`）
4. `POST /output-media-url` `{"media_id"}` → 签名读取地址

引用对象：`{"media_path","media_id","media_url","reference_type":"BASE"}`。

## HappyWan 图生视频 `POST /generations/image-to-video`

首尾帧模式（页面「首尾帧」，`generation_mode: "auto"`）：首帧（`BASE`）、尾帧（`LAST_FRAME`）给一张或两张都行，prompt 可选，不能带参考音频。页面实际发出的请求体：
```json
{"generation_mode": "auto",
 "reference_images": [{…首帧, "reference_type": "BASE"}, {…尾帧, "reference_type": "LAST_FRAME"}],
 "prompt": "…", "generate_audio": true, "output_format": "mp4", "resolution": "1080P",
 "aspect_ratio": "adaptive", "duration": -1, "sample_count": 1, "model": "happywan"}
```
参考图片模式（页面「参考图片」，`generation_mode: "reference"`）：1–50 张参考图（`BASE`），可带 ≤10 段参考音频，提示词里用“图1”“音频1”指代；其余字段同上。

## HappyWan 视频生视频 `POST /generations/video-to-video`

`generation_mode`：`reference`（参考生视频）、`edit`（视频编辑，时长跟随原片，画幅只能 adaptive）、`extend`（视频延长，画幅只能 adaptive）。参考视频 1–10 个（mp4/mov，24–60 FPS，≤200 MB，单个 2–45 s，合计 ≤45 s，边长 240–4096），参考图 ≤50 张、参考音频 ≤10 段可选；prompt 可选。

## 参数范围（页面配置）

| 项 | 取值 |
|---|---|
| model | `happywan` |
| duration | 2–45 s，步长 1；`-1` = 自动（页面默认开“自动时长”，由模型定） |
| resolution | `480P` / `720P` / `1080P`（大写，默认 1080P） |
| aspect_ratio | `adaptive`（默认）/ 21:9 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16 |
| sample_count | 1 或 2 |
| output_format | `mp4` / `mov` |
| reference_images | ≤50 张，≤30 MB，边长 240–8000，宽高比 1:8–8:1 |
| reference_audios | ≤10 段，mp3/wav，≤15 MB，单段 2–45 s，合计 ≤45 s（仅参考图片模式） |
| prompt | ≤25000 字符 |
| generate_audio | 默认 true |

没有 Magi-2 的 `enhance_prompt`。

## 结果

- 提交回复含 `generation_id`、`status: "Pending"`；`GET /generations/<id>` 轮询，`Pending → Running → Succeeded`（终态还有 `Failed / PartiallySucceeded / Cancelled`），成功后 `generations.media_result[].media_url` 为签名下载地址。
- 输出 1080P：竖版 1080×1920、横版 1920×1080，真正的 24 fps（没有重复帧），带 AAC 音轨。成片也按 24 fps 出（`edit.FPS`）。

## 实测（2026-12-10，9:16，首尾帧模式只给首帧）

提示词只写镜头、动作、台词和“写实真人电影质感，台词用中文普通话说出，口型同步；画面中不要出现字幕”，不写任何背景、雪、语速、尾字要求。

**耗时**：约 45 秒渲染 / 1 秒视频，比 Magi-2 慢 2–3 倍。3 s 约 2 分钟，5 s 约 4 分钟，8 s 约 6 分钟，21 s 约 16 分钟，30 s 约 25 分钟。40 s 的组两次、45 s 的组一次都在约 27–28 分钟时失败（`当前服务暂时不可用…调用 HappyWan 查询超时，请稍后重试`），所以页面虽然允许 45 s，单次生成实际要控制在 Lumos 超时之前（流水线片段组上限见 `render.GROUP_MAX_SECONDS`）。

**同期声和语速**
- 生成普通话台词，口型同步，带环境音。
- 不把台词铺满时长：开头约 0.15 秒就开口，4–5 字/秒说完，剩下的时间演动作。3 秒片段 5 字 0.75–1.8 秒说完；5 秒片段 14 字 0.15–4.1 秒说完；尾字都没被截。
- 自动时长（`-1`）给得偏长：8 字台词加一个铲煤动作给了 8 秒。

**画面**
- 背景自己会动：没写背景，烟、旗、背景群演、飘雪都一直在动（画面顶部相隔 0.25 秒的帧差全程约 4，定住的话 <1）。
- 关键帧画满运动模糊的雪线和雪雾，视频里也变成下落的雪和翻滚的雾，没有定住。
- 片尾没有静止帧。
- 首帧模式下构图从首帧出发，没写机位变化时景别不变（“近景”写了也停在首帧的中景）。

**多镜头（一次生成按时间硬切）**
- 21 秒 4 镜：硬切在 5.25 / 10.42 / 15.54 秒（计划 5 / 10 / 15，晚 0.25–0.54 秒），帧差 35–52；切开后逐镜转写发现第 2 镜（先甩煤再说话）的后半句「加完就真没了」拖进了第 3 镜开头 0.5 秒（整段转写的时间戳看不出来）——测试提示词没写流水线自带的“每句台词只在它所属的镜头里说，不拖进下一个镜头”，先动作后说话的镜头窗口也给得紧；服装、人物一致；第 4 镜（组里没有首帧）木牌上的「零下四十」四个大字画得完全正确、整镜稳定。
- 30 秒 6 镜（约 25 分钟）：硬切在 5.04 / 10.0 / 15.0 / 21.0 / 25.0 秒，和计划差 ≤0.04 秒；切开后逐镜转写，5 句台词都在自己的镜头里；30 秒里人物、服装一致，第 5 镜木牌字又画对了。
- 40 秒 7 镜两次、45 秒 8 镜一次（2026-12-11 复测），都在约 27–28 分钟时“查询超时”失败。

**参考图片模式（2026-12-11）**：参考图 = 两张定妆照（三视图 + 头像）+ 首镜关键帧，提示词写“图1是厨师的定妆照；图2是女孩的定妆照；图3是镜头1的构图”，同一组镜头再用首帧模式（同一张关键帧当首帧）对照。
- 人物：两人的服装、发箍、眼镜、毛巾、上衣花纹都和定妆照一致，比首帧模式更贴定妆照。
- 构图：只是参考关键帧（人物位置、景别都重新安排），背景比首帧模式简单（首帧模式保留了帐篷、灯、排队的人）。
- 切点 4.83 / 9.75 / 14.71 秒（计划 5 / 10 / 15，早 0.17–0.29 秒），切开逐镜转写台词都在各自镜头里。
- 帧率：21 秒组的画面是 18 帧/秒补成 24 fps，每 4 帧有 1 帧和前一帧相同（505 帧里 118 帧），直接用会顿；只给定妆照的 6 秒单镜没有这个问题。`edit` 对重复帧超过 10% 的片段先 `mpdecimate` 再帧融合。
- 耗时：21 秒 1185 秒，首帧模式同组 932 秒；6 秒单镜 408 秒。

**Gemini**（`https://lumos.diandian.info/winky/gemini/v1/models/gemini-3.8-flash:generateContent`）：工作流里只用来做语音转写，只发音频，不发图片和视频。
- 鉴权：请求头 `x-goog-api-key`。
- `generationConfig.thinkingConfig.thinkingLevel = "high"` 有效。
- 支持在 `inlineData` 里直接放音频（16 kHz 单声道 MP3，几 MB 以内）。
- 转写中文台词准确，时间戳大致可用，再用音频能量校准。
- 给了预期台词它会照抄，所以成片逐镜听台词时不给字幕（盲转写）。
