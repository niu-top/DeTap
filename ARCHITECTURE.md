# DeTap 架构说明

<p>
  <img src="app/static/brand/detap-wordmark.svg" width="180" alt="DeTap 品牌标志">
  <img src="app/static/brand/shenzhi-lean.png" width="120" alt="DeTap 吉祥物沈栀">
</p>

DeTap 当前是 **Windows 本地优先的桌面应用**。C# 管窗口，内嵌 WebView2 显示界面，Python 管曲库并启动分析任务。用户双击后进入 DeTap 自己的窗口，音频分析和项目保存都在本机执行。

## 技术框架

| 部分 | 技术 | 代码入口 |
| --- | --- | --- |
| Windows 桌面窗口 | C# WinForms、WebView2、Windows 原生标题栏和高 DPI 缩放 | [DesktopWindow.cs](packaging/DesktopWindow.cs) |
| 应用界面 | 原生 HTML、CSS、JavaScript，使用路径和 URL 锚点管理页面 | [entry.html](app/static/entry.html)、[index.html](app/static/index.html)、[app.js](app/static/app.js) |
| 谱面和播放 | SVG 六线谱、Web Audio、AudioWorklet 和 Signalsmith Stretch | [tab.js](app/static/tab.js)、[播放控制](app/static/app.js)、[Signalsmith Stretch](app/static/vendor/SignalsmithStretch.mjs) |
| 数据接口与后台任务 | Python `ThreadingHTTPServer`、HTTP/JSON 接口、单曲分析队列、独立工作进程 | [desktop.py](app/desktop.py)、[server.py](app/server.py)、[worker.py](app/worker.py) |
| 分析与打包 | FFmpeg、PyTorch、ONNX Runtime、NumPy/librosa；PowerShell、Inno Setup | [分析脚本](app/worker.py)、[模型入口](app/guitar_lead.py)、[packaging](packaging/) |

```mermaid
flowchart LR
    A["DeTap.exe<br/>WinForms + WebView2"] --> B["HTML / CSS / JS<br/>首页、曲库、播放器"]
    A --> C["desktop.py<br/>启动本地引擎"]
    B <-->|"本机 HTTP：JSON / 音视频"| D["server.py<br/>曲库与任务队列"]
    C --> D
    D -->|"逐首启动"| E["worker.py<br/>转码、分轨与识别"]
    E --> F["项目目录<br/>音轨、谱面、进度"]
    D <--> F
```

## 从启动到出谱

1. Windows 窗口启动随包的 Python 引擎。引擎就绪后，内嵌界面访问本机端口 `18775`。开发启动脚本单独使用 `8771`。
2. 用户选文件、确认项目名和路径，界面把文件交给 `/api/upload`。服务创建项目目录并排队，曲库和首页通过项目接口读状态。
3. [worker.py](app/worker.py) 先用 FFmpeg 转为统一的 WAV，再用 **Demucs htdemucs_6s** 拆出人声、鼓、贝斯、吉他、钢琴和其他六轨。
4. **CREMA** 计算和弦概率，代码补做音级能量核验和小节内换和弦判断。**Beat This!** 提供节拍和重拍，小节网格、速度和调性再由代码综合推断。相关实现见 [analyze.py](poc/analyze.py) 和 [chord_ext.py](poc/chord_ext.py)。
5. 主音优先使用吉他轨，经 **Basic Pitch** 检测音高及起音，再由 FretFlow 解码得到音符事件。前端把事件排到吉他弦和品位上，按同一条时间轴同步原视频、波形和谱面。见 [guitar_lead.py](app/guitar_lead.py)、[lead_decode.py](app/lead_decode.py) 和 [tab.js](app/static/tab.js)。

## 项目数据

桌面版默认把数据放在安装目录旁的 `DeTap Data`，开发版使用 `app/songs`。选了自定义保存目录的项目，由曲库中的 `.locations` 记录位置。

| 文件 | 内容 |
| --- | --- |
| `meta.json`、源音视频 | 项目名称、原始文件名与基础信息 |
| `original.wav`、`stems/`、`peaks.json` | 播放音频、六轨文件、波形缓存 |
| `progress.json`、`worker.log` | 处理阶段、百分比和分析日志 |
| `analysis.json`、`melody.json` | 自动识别的和弦、节拍、小节和主音事件 |
| `overrides.json`、`melody_overrides.json` | 手工修改，读取时叠加到自动结果 |

主题选择和最近打开列表分别由 [theme.js](app/static/theme.js) 与 [recent-projects.js](app/static/recent-projects.js) 写入浏览器本地存储。桌面版的 WebView 配置目录也位于 `DeTap Data` 下。

## 界面与品牌设计

- **视觉语言**采用唱片封套、唱片纹理和克莱因蓝。像素字体、黑白星星和轻动效集中在首页，曲库和曲谱区优先保证曲名、波形和音符可读。
- **品牌素材**统一放在 [app/static/brand](app/static/brand/)。这里包括 DeTap 的字标与应用标志、沈栀的不同姿态、首页背景视频和封套纹理。Windows 图标使用 [DeTap.ico](packaging/DeTap.ico)。
- **界面样式**由 [style.css](app/static/style.css) 提供基础布局，[klein.css](app/static/klein.css) 提供白天与黑夜主题及各功能页样式，[launch.css](app/static/launch.css) 处理首页。主题切换也会同步到 Windows 标题栏。

## 当前版本的边界

- 桌面安装包使用 CPU 推理。设置能实测 CPU 分轨并检测 GPU；GPU 是否能运行分轨取决于当前推理环境。模型下载、同步更新和轻量档自动切换仍待接入。
- 当前导出包括主音六线谱 SVG、主旋律 MIDI、和弦 JSON，以及原曲与分轨 WAV。
- [build-portable.ps1](packaging/build-portable.ps1) 先准备运行环境和权重，[build-desktop.ps1](packaging/build-desktop.ps1) 再构建桌面窗口和安装器。仓库保存源码和界面素材，生成的安装包、模型权重和个人项目由本机或发布包管理。
