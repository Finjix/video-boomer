# Lumos 接口：Magi-2 和 Nano Banana 3

剧情工作流用 Magi-2 参考图片模式（`lumos_api.lumos.submit_image_to_video`）生成 1080p 片段，用 Nano Banana 3（`lumos_api.lumos.submit_nano_banana`）画参考图。哪些图怎么用见[参考图从哪来](drama-script-spec.md#参考图从哪来)。

Magi-2 接口于 2026-12-02 从 Legil 页面探得：用已登录的浏览器打开 `legil/video-ai/image-to-video`、`video-to-video` 页面，拦截「创建视频」的提交请求（不发出），并读取页面 JS 的表单配置，再真实生成验证。页面更新后用 `probe/capture.py`（手动点页面）或 `probe/drive.py`（无头浏览器）重新探，两者都拦下提交，不花额度。

## 认证和上传

与其他 Lumos 模型相同，见 [lumos-api](https://github.com/Finjix/lumos-api)。上传素材用 `lumos.upload(path, "image-to-video")`（视频生视频页面用 `"video-to-video"`）。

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
| enhance_prompt | 页面默认 true；`lumos_api` 默认 **false** |

## 结果

- 提交回复含 `generation_id`、`status: "Pending"`。
- `GET /generations/<id>` 轮询；状态 `Pending → Running → Succeeded`（终态还有 `Failed / PartiallySucceeded / Cancelled`）。
- 成功后 `generations.media_result[].media_url` 为签名下载地址。
- 实测：Magi-2 4 s 1080p 16:9 约 80–110 s，输出 1920×1080 MP4。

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

**输出帧特性**（2026-12-23 用 2026-12-21 的五段 4–18 秒片段复测）
- 输出是 25 fps，实际是 24 帧/秒的画面加每秒一个重复帧（第 24、49、74… 帧）。片段下载后 `media.drop_repeats` 找出重复帧的位置并去掉，得到 24 fps 片段，时长和声音不变，成片也是 24 fps；找不到规律的重复帧就保留原片。不用 FFmpeg 的 `decimate=cycle=25`，它会弄乱开头；也不能直接转 `fps=24`，每秒会顿一下。单独的 `i2v`、`v2v` 命令不处理，仍是 25 fps。
- 每段最后一帧常是静止的，`motion_stats` 把它排除在可用范围外。

**耗时与并发**
- 参考图模式从开始生成到下载完：4 秒约 1 分钟，14 秒约 4 分钟，18 秒约 5 分钟（2026-12-21，五段同时提交）。
- 10 路并发提交没有被拒，20 段约 5 分钟完成。

**提示词**
- “憋红了脸”这类颜色描述会把整张脸染成不自然的颜色。

## Nano Banana 3 参考图

- 模型 `gemini-nano-banana-3`。带参考图走 `/generations/image-to-image`（`generation_mode: image_generate`，图用 `lumos.upload(path, "image-to-image")` 上传），不带图走 `/generations/text-to-image`。
- 最多 14 张参考图，其中最多 4 张保持人物一致的人像、10 张要画进画面的物体图。分辨率 1K–8K，一次 1–4 张，工作流每次只要一张。要几张只出了一部分时任务状态是 `PartiallySucceeded`，`lumos.wait` 当作失败抛出。
- 实测（2026-12-22）：2K 约 1 分钟，PNG 约 2700×1500（2720×1530 和 2752×1536，不一定正好 16:9），脸和衣着贴近定妆照，皮肤和雪地细节干净。
- 反常的大小要画在图里：“只到大人胸口”的小帐篷，Seedance 2.6 单凭文字连拍四条都是成人帐篷，给它一张画对的参考图后始终是小帐篷，但构图、机位和站位也几乎照搬那张图。
