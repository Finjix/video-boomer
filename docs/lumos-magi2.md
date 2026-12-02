# Lumos Magi-2 接口（探测结果，2026-12-02）

来源：用已登录的无头浏览器驱动 `legil/video-ai/text-to-video` 与 `image-to-video` 页面，点击「创建视频」时拦截提交请求（不发出），并读取页面 JS 中 Magi-2 的表单配置；随后用 `boomer` 客户端各真实生成一条 4 秒视频验证。

## 认证

- 飞书扫码登录后得到长期 Cookie `lumos_refresh_token`（`boomer/login.py`，DPAPI 加密存于 `%APPDATA%\video-boomer\credentials.json`）。
- `POST https://lumos.diandian.info/marauders-map/lumos-auth/refresh`（带 Cookie）→ `data.lumos_access_token`，约 30 分钟有效。
- 业务请求：`Authorization: LumosBearer <access_token>`，基址 `https://lumos.diandian.info/legil/server`，回复 `{"code":0,"data":...}`。

## 上传素材（与 video-reskin 相同）

1. `POST /input-media-url` `{"file_name","generation_type":"image-to-video"|"text-to-video"}` → `media_id, media_path, media_url(签名 PUT 地址), content_type`
2. `PUT media_url` 上传文件字节
3. `POST /upload-callback`（multipart，`file_id=<media_id>`）
4. `POST /output-media-url` `{"media_id"}` → 签名读取地址

引用对象：`{"media_path","media_id","media_url","reference_type":"BASE"}`。

## 文生视频 `POST /generations/text-to-video`

```json
{"prompt": "…", "enhance_prompt": true, "generate_audio": true, "resolution": "1080p",
 "aspect_ratio": "16:9", "duration": 5, "sample_count": 1, "model": "magi-2"}
```
可选 `reference_audios: [引用对象]`（最多 5 个，mp3/wav，≤14 MB，2–30 s）。

## 图生视频 `POST /generations/image-to-video`

参考图片模式（prompt 必填，可带参考音频）：
```json
{"generation_mode": "image", "reference_images": [{…, "reference_type": "BASE"}],
 "reference_audios": [{…}], "prompt": "…", "generate_audio": true, "enhance_prompt": true,
 "resolution": "1080p", "aspect_ratio": "16:9", "duration": 5, "sample_count": 1, "model": "magi-2"}
```
首尾帧模式（prompt 可选，首帧必填，无参考音频）：
```json
{"generation_mode": "frames", "reference_images": [{…首帧, "reference_type": "BASE"}, {…尾帧, "reference_type": "LAST_FRAME"}], …同上}
```

## 参数范围（页面配置）

| 项 | 取值 |
|---|---|
| model | `magi-2` |
| duration | 4–30 s，步长 1，默认 5 |
| resolution | 仅 `1080p` |
| aspect_ratio | 21:9 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16，默认 16:9 |
| sample_count | 仅 1 |
| reference_images | ≤10 张，≤28 MB，边长 16–10000，总像素 ≤16M |
| prompt | ≤15000 字符 |
| generate_audio / enhance_prompt | 默认均为 true |

视频生视频（`/generations/video-to-video`）同样支持 magi-2：参考视频 ≤5 个、mp4/mov、≤190 MB、总时长 2–30 s，另可加参考图片和音频；本次未探测其提交体。

## 结果

- 提交回复含 `generation_id`、`status: "Pending"`。
- `GET /generations/<id>` 轮询；状态 `Pending → Running → Succeeded`（终态还有 `Failed / PartiallySucceeded / Cancelled`）。
- 成功后 `generations.media_result[].media_url` 为签名下载地址。
- 实测：4 s 1080p 16:9 约 80–90 s 完成，输出 1920×1080 MP4。
