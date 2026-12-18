# 后端需求规格（交给 Codex 实现）

目标：实现 `app.py`，一个 Flask 后端，为已有的前端（`static/`）提供音乐搜索、播放代理、歌词、下载能力。数据来源是 PyPI 包 `musicdl==2.14.2`。

**硬性要求：不要改 `static/` 下任何文件。** 前端是既定的，后端必须适配它现有的调用方式。功能验收看最后面的清单。

---

## 1. 运行环境

- Python 3.13，虚拟环境在 `.venv/`（已装好 flask 3.1.3、musicdl 2.14.2、requests）
- 运行目录就是本文件所在目录
- 监听 `127.0.0.1`，端口取环境变量 `PORT`，默认 5000
- `app.py` 里必须存在模块级变量 `app`（Flask 实例），因为 `desktop.py` 会 `from app import app` 把它塞进 WebView2 窗口
- 直接用 `python app.py` 也要能独立跑起来
- 音频/下载文件目录、下载产物都放在本目录下

## 2. 必须实现的接口

前端 `static/app.js` 已经按下面这些写死，字段名一个都不能改。

### GET `/`
返回 `static/index.html`。

### GET `/static/<path:fname>`
返回 `static/` 下的静态文件。

### GET `/api/sources`
返回 JSON 数组，每项：
```json
{"id": "MiguMusicClient", "label": "咪咕音乐", "short": "Migu", "default": true}
```
固定四个源，顺序固定，只有咪咕 `default: true`：
1. `MiguMusicClient` / 咪咕音乐 / Migu
2. `NeteaseMusicClient` / 网易云音乐 / Netease
3. `KuwoMusicClient` / 酷我音乐 / Kuwo
4. `QQMusicClient` / QQ音乐 / QQ

### GET `/api/search?q=<关键词>&sources=<逗号分隔的 source id>`
SSE 流（`text/event-stream`），按 event 名区分：

```
event: source_start   data: {"source":"MiguMusicClient","label":"咪咕音乐"}
event: result         data: {"token":"...","source":"Migu","source_label":"咪咕音乐","song_name":"...","singers":"...","album":"...","ext":"mp3","file_size":"6.97 MB","duration":"00:03:02","cover_url":"https://...","has_lyric":true,"lossless":false}
event: source_done    data: {"source":"MiguMusicClient","count":8,"timed_out":false}
event: source_error   data: {"source":"MiguMusicClient","message":"..."}
event: done           data: {"count":9}
```

要求：
- **逐条流式推送**：每解析出一首就立刻发一个 `result`，不能等整轮搜索结束
- **多源并发**：每个源独立线程，互不阻塞
- **看门狗**：单源超过 35 秒没结束就放弃，发 `source_done` 并把 `timed_out` 设 true
- `sources` 为空或非法时，用默认源（咪咕）
- `q` 为空返回 400 `{"error":"请输入搜索关键词"}`
- 不传 `sources` 参数时默认只搜咪咕

### GET `/api/stream/<token>`
音频代理。前端 `<audio src>` 直接用它播放：
- 必须支持 `Range` 请求头，返回 `206 Partial Content` + `Content-Range`
- 透传正确的 `Content-Type`（`audio/mpeg` / `audio/flac` / `audio/mp4` 等，按 ext 推断）
- 上游请求要带 `verify=False`（部分平台证书有问题）、`stream=True`
- token 无效返回 404

### GET `/api/cover/<token>`
封面代理，把上游 cover_url 的图流转回来，`Content-Type` 用上游的。没有封面返回 404。

### GET `/api/lyric/<token>`
返回 `{"lyric": "LRC 文本"}`。没歌词返回 `{"lyric": ""}`。注意：musicdl 部分源的 lyric 字段是 `None` 或 `'NULL'`，要统一成空串。

### POST `/api/download`
请求体 `{"token": "..."}`，返回 `{"download_id": "..."}`；失败返回 `{"error": "说明"}`。
- 后台线程分块下载（256KB 一块），落盘到 `downloads/<源的 short 名>/<歌曲名> - <歌手>.<ext>`
- 文件名要清洗 `\/:*?"<>|` 这些非法字符，长度截断
- 先写 `.part` 再 `os.replace` 改名
- token 过期返回 error 提示"曲目已过期，请重新搜索"

### GET `/api/download/<download_id>/progress`
SSE，event 名 `progress`，data 字段：
```json
{"status":"downloading","total":12345,"downloaded":6789,"speed":1048576,"name":"xxx.flac","path":"...","message":""}
```
- `status` 取值：`downloading` / `done` / `error`
- `done` 和 `error` 发完就结束流
- 每 0.3 秒推一次

### GET `/api/file/<download_id>`
把下载好的文件以 `as_attachment=True` 返回，供前端"保存到本地"。未完成返回 404。

## 3. musicdl 2.14.2 集成要点（重要，别踩坑）

这个版本和网上老教程不一样，签名已经变了：

```python
from musicdl import musicdl

client = musicdl.MusicClient(
    music_sources=['MiguMusicClient'],
    init_music_clients_cfg={'MiguMusicClient': {'search_size_per_source': 8, 'disable_print': True}},
).music_clients['MiguMusicClient']

urls = client._constructsearchurls(keyword=kw, rule={}, request_overrides={})

# 注意：没有 progress_id 参数（老版本有，2.14 已移除，多传会 TypeError）
client._search(
    keyword=kw,
    search_url=url,
    request_overrides={},
    song_infos=bucket,      # list，结果会边解析边 append 进来
    progress=progress,      # 任何有 add_task/update 方法的对象即可
)
```

要点：
- `_search` 每解析一首就 append 到 `song_infos`，所以要一边 append 一边读（监听 list 长度变化）来做到流式推送
- `progress` 参数要用一个空壳对象（有 `add_task` 返回任意值、`update`/`advance` 等 `__getattr__` 兜底），不要引入 rich 的 Progress 去渲染终端
- 歌曲对象属性：`song_name`、`singers`、`album`、`ext`、`file_size`（字符串，如 "6.97 MB"）、`duration`（"00:03:02"）、`cover_url`、`lyric`、`identifier`、`download_url`、`source`（如 "Migu"）
- 用 `identifier` 做去重
- 播放/下载时要把 `client.default_download_headers` / `default_download_cookies` 和歌曲对象上的同名属性合并后一起带上，否则部分源会 403

## 4. 稳定性要求

- 不要在请求线程里做长时间阻塞的操作（搜索解析放到工作线程）
- 所有异常都要兜住并转成 SSE 的 `source_error` / `progress` 的 error，不能让一个源崩掉整个搜索
- 下载并发要加锁保护共享状态
- 日志用标准 logging，写到控制台即可

## 5. 验收清单（必须全部通过）

1. `python app.py` 能启动，`http://127.0.0.1:5000/` 返回 200
2. `GET /api/sources` 返回 4 个源，只有咪咕默认开启
3. `GET /api/search?q=周杰伦&sources=MiguMusicClient` 能逐条返回结果，至少 3 首，字段完整
4. 取第一首的 token，`GET /api/stream/<token>` 带 `Range: bytes=0-2047` 返回 206，`Content-Range` 正确，前 4 字节是 `fLaC` 或 `ID3`/`\xff\xfb`
5. `GET /api/cover/<token>` 返回 200 且 `Content-Type` 是图片
6. `GET /api/lyric/<token>` 返回 JSON，`lyric` 字段是 LRC 文本
7. `POST /api/download` 能启动下载，`progress` 最终状态 `done`，`GET /api/file/<id>` 能拿到文件
8. 四个源（咪咕、网易云、酷我、QQ）都要能搜出结果