# Lumos Magi-2 视频与 GPT-Image-2.6 图片接口（探测结果，2026-12-02）

来源：用已登录的无头浏览器驱动 `legil/video-ai/image-to-video`、`video-to-video` 与 `legil/image-ai/text-to-image`、`image-to-image` 页面，点击「创建视频 / 创建图片」时拦截提交请求（不发出），并读取页面 JS 中的表单配置；随后用 `boomer` 客户端真实生成验证（首尾帧图生视频、视频生视频各一条 4 秒视频，文生图一张）。

## 认证

- 飞书扫码登录后得到长期 Cookie `lumos_refresh_token`（共用包 [lumos-api](https://github.com/Finjix/lumos-api) 的 `lumos_api/login.py`，DPAPI 加密存于 `%APPDATA%\lumos-api\credentials.json`；换到的 access token 也存在那里供所有进程共用）。
- `POST https://lumos.diandian.info/marauders-map/lumos-auth/refresh`（带 Cookie）→ `data.lumos_access_token`，约 30 分钟有效。
- 业务请求：`Authorization: LumosBearer <access_token>`，基址 `https://lumos.diandian.info/legil/server`，回复 `{"code":0,"data":...}`。

## 上传素材（与 video-reskin 相同）

1. `POST /input-media-url` `{"file_name","generation_type"}` → `media_id, media_path, media_url(签名 PUT 地址), content_type`；`generation_type` 用对应页面类型（`image-to-video` / `video-to-video` / `image-to-image`）
2. `PUT media_url` 上传文件字节
3. `POST /upload-callback`（multipart，`file_id=<media_id>`）
4. `POST /output-media-url` `{"media_id"}` → 签名读取地址

引用对象：`{"media_path","media_id","media_url","reference_type":"BASE"}`。

## Magi-2 图生视频 `POST /generations/image-to-video`

参考图片模式（prompt 必填，可带参考音频）：
```json
{"generation_mode": "image", "reference_images": [{…, "reference_type": "BASE"}],
 "reference_audios": [{…}], "prompt": "…", "generate_audio": true, "enhance_prompt": false,
 "resolution": "1080p", "aspect_ratio": "16:9", "duration": 5, "sample_count": 1, "model": "magi-2"}
```
首尾帧模式（prompt 可选，首帧必填，无参考音频）：
```json
{"generation_mode": "frames", "reference_images": [{…首帧, "reference_type": "BASE"}, {…尾帧, "reference_type": "LAST_FRAME"}], …同上}
```

## Magi-2 视频生视频 `POST /generations/video-to-video`

```json
{"reference_videos": [{…, "reference_type": "BASE"}], "reference_images": [{…}], "reference_audios": [{…}],
 "prompt": "…", "generate_audio": true, "enhance_prompt": false, "resolution": "1080p",
 "aspect_ratio": "16:9", "duration": 5, "sample_count": 1, "model": "magi-2"}
```
参考视频 1–5 个（mp4/mov，≤190 MB，总时长 2–30 s，必填）；参考图片、参考音频可选；prompt 必填；输出时长由 `duration` 决定（不同于 Seedance 视频编辑跟随原片时长）。

## Magi-2 参数范围（页面配置）

| 项 | 取值 |
|---|---|
| model | `magi-2` |
| duration | 4–30 s，步长 1，默认 5 |
| resolution | 仅 `1080p` |
| aspect_ratio | 21:9 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16，默认 16:9 |
| sample_count | 仅 1 |
| reference_images | ≤10 张，≤28 MB，边长 16–10000，总像素 ≤16M |
| reference_audios | ≤5 段，mp3/wav，≤14 MB，2–30 s |
| prompt | ≤15000 字符 |
| generate_audio | 默认 true |
| enhance_prompt | 页面默认 true；本项目默认 **false**（CLI `--enhance` 开启） |

## GPT-Image-2.6（图像 AI）

模型：`gpt-image-2.6-flare`（GPT-Image-2.6 Flare，页面默认）、`gpt-image-2.6-sunburst`（GPT-Image-2.6 Sunburst），两者表单相同。

文生图 `POST /generations/text-to-image`：
```json
{"prompt": "…", "output_format": "png", "aspect_ratio": "1:1", "resolution": "1K", "quality": "auto",
 "background": "auto", "sample_count": 1, "model": "gpt-image-2.6-flare"}
```
图生图 `POST /generations/image-to-image`：同上，另加 `"reference_images": [{…, "reference_type": "BASE"}]`（必填，≤16 张，≤50 MB，png/jpg/jpeg/webp）。

| 项 | 取值 |
|---|---|
| prompt | 必填，≤32000 字符 |
| output_format | png（默认）/ jpeg / webp |
| aspect_ratio | 1:1（默认）/ 2:3 / 3:4 / 4:5 / 9:16 / 16:9 / 5:4 / 4:3 / 3:2 / adaptive |
| resolution | 1K（默认）/ 2K / 4K（实验性）；aspect 为 adaptive 时不传 |
| quality | low / medium / high / xhigh / max / auto（默认） |
| background | auto（默认）/ opaque / transparent（jpeg 无 transparent） |
| output_compression | 0–100，默认 100，仅 jpeg/webp |
| sample_count | 1–10，默认 1 |

## 结果

- 提交回复含 `generation_id`、`status: "Pending"`。
- `GET /generations/<id>` 轮询；状态 `Pending → Running → Succeeded`（终态还有 `Failed / PartiallySucceeded / Cancelled`）。
- 成功后 `generations.media_result[].media_url` 为签名下载地址。
- 实测：Magi-2 4 s 1080p 16:9 约 80–110 s，输出 1920×1080 MP4；GPT-Image-2.6 1K 1:1 low 约 10 s，输出 1024×1024 PNG。

## 实测补充（2026-12-02，AI 剧情视频工作流）

**Magi-2 同期声**
- 开启 `generate_audio` 后，Magi-2 会根据提示词里引号中的中文台词生成普通话配音，口型同步，环境音（风雪等）也一起生成。
- 首帧模式（`frames`）和参考图模式都有声音。
- Magi 会把台词铺满生成时长：4 秒的片段里，一句约 8 字的台词大约从 1 秒说到 4 秒。

**首帧模式 vs 参考图模式**
- 首帧模式下构图被首帧锁定，人物还原最好。
- 两种模式都能在一次生成里按时间切出多个镜头（写成“镜头1（0–3秒）…”）。2026-12-04 实测 9 秒 3 镜、竖版：
  - 首帧模式：两个硬切在 2.48/4.96 秒（计划 2.49/4.98），帧差 42–47（镜头内运动一般 <5），台词都落在各自镜头里、在切点前说完，服装道具一致；第二镜近景仰拍时背景变成了天空，提示词要写死背景。用时约 2.5 分钟。
  - 参考图模式（定妆照 + 3 张关键帧）：硬切在 2.40/5.12 秒，开头 0.4 秒内多出两次闪切；背景和构图更贴关键帧，但配角服装换了。

**输出帧特性**（剪辑时必须处理）
- 输出是 25fps，实际是 24 帧/秒的画面加每秒一个重复帧（第 24、49、74… 帧）。成片现在按 25fps 输出，原帧直接用；如果要转 24fps，要用 `decimate=cycle=25`，直接用 `fps=24` 会每秒顿一下。
- 每段末尾约 0.12–0.24 秒几乎静止，出点要放在这段之前，否则切镜前会卡一下。

**耗时与并发**
- 4–5 秒 1080p 的片段约 1.5–2.5 分钟。
- 10 路并发提交没有被拒，20 段约 5 分钟完成。

**提示词**
- “憋红了脸”这类颜色描述会把整张脸染成不自然的颜色。

**GPT-Image-2.6**
- 2K、quality high 约 20–30 秒一张。
- 能准确渲染中文屏幕文字和灯牌文字。
- 参考图用角色三视图定妆照时，人物还原度很高，但定妆照里的手持道具也会被带进画面，要在提示词里排除。
- 参考图是 4MB 以上的 PNG 时，服务端拉取可能超时（报错“素材 URL 拉取超时”）。转成 JPEG（约 1–2MB）再上传就好。

**Gemini-neon**（`https://lumos.diandian.info/winky/gemini/v1/models/gemini-4-neon:generateContent`）
- 鉴权：请求头 `x-goog-api-key`。
- `generationConfig.thinkingConfig.thinkingLevel = "high"` 有效。
- 支持在 `inlineData` 里直接放图片、音频和视频（360–480p 的代理文件，几 MB 以内）。
- 转写中文台词准确，时间戳大致可用，再用音频能量校准。
- 质检时偶尔误报“画面有多余字幕”，需要人工核实。
