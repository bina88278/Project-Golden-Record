# Project Golden Record

**Voyager** — 一个自制的桌面音乐播放器。聚合多个音源搜索、解析、播放，带歌词滚动、歌单、下载归档，以及一套金唱片开场的太空主题界面。

界面用 Flask 做后端、pywebview（WebView2）承载窗口，所以它是真正的桌面程序，不是浏览器标签页。

---

## 下载就能用（不需要装 Python）

1. 直接点这个链接下载：**https://github.com/bina88278/Project-Golden-Record/releases/latest/download/Voyager-1.0.0-win64.zip** （约 89 MB，不需要 GitHub 账号）
2. 解压到任意目录（**整个文件夹一起解压，`_internal` 目录必须和 `Voyager.exe` 待在一起**）
3. 双击 `Voyager.exe`，等几秒窗口就出来了

要求：Windows 10 / 11。Win11 自带 WebView2 运行时；Win10 如果打开是空白窗口，装一次 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) 即可。

第一次运行会在 exe 同级生成三个文件夹，它们都是你自己的数据，随时可以连程序一起搬走：

- `data\` — 歌单、设置
- `downloads\` — 下载归档
- `行星音乐\` — 没有 E 盘时的音乐存放位置

## 源码运行（想改代码的人）

1. 安装 [Python 3.11+](https://www.python.org/downloads/)，安装时勾选 **Add Python to PATH**
2. 把本仓库 clone 或下载到本地
3. 双击 `setup.bat`，自动创建 `.venv` 并装依赖（首次 3~8 分钟，需联网）
4. 之后双击 `启动.bat` 启动，`停止.bat` 退出

## 音乐存放位置

默认下载到 `E:\行星音乐\`，下面分 `歌曲`、`专辑`、`歌词`、`缓存歌曲文件`、`主题词`。没有 E 盘会自动退回到程序目录下的 `行星音乐`。想指定别处：

```
setx VOYAGER_MUSIC_DIR "D:\我的音乐"
```

## 常见问题

**双击没反应 / 一直转圈**
程序默认占用 5000 端口。打开任务管理器结束所有 `Voyager.exe` 再启动；源码模式下双击 `停止.bat`。

**窗口一片空白**
多半缺 WebView2 运行时，按上面的链接装一次。

**搜不到歌 / 点了没声音**
音源来自第三方站点，接口随时可能变，换一个音源（搜索栏下方的来源切换）再试。

**歌单丢了**
歌单在 `data/playlist.json`，备份这个文件就够。

## 说明

个人自用工具，通过公开接口聚合第三方音乐站点做在线播放，不存储、不分发任何音频文件。仅供学习和个人使用，请支持正版。
