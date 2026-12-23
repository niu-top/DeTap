# DeTap

<p>
  <img src="app/static/brand/detap-wordmark.svg" width="180" alt="DeTap 品牌标志">
  <img src="app/static/brand/shenzhi-import.png" width="104" alt="DeTap 吉祥物沈栀">
</p>

DeTap 是 Windows 本地吉他扒谱与练习工具。它从音视频生成主音六线谱、和弦和节拍，也支持分轨试听、变速和 A–B 循环。

技术栈为 **C# WinForms + WebView2、原生 HTML/CSS/JavaScript、Python 本地分析引擎**。启动链路、模型分工、文件格式与界面设计见 [DeTap 架构说明](ARCHITECTURE.md)。

| 目录 | 职责 |
| --- | --- |
| [app/static](app/static/) | 首页、曲库、播放器、六线谱和设置 |
| [app](app/) | 本地接口、曲库、任务队列和音频分析进程 |
| [poc](poc/) | 和弦、节拍和主音评测代码 |
| [packaging](packaging/) | Windows 桌面窗口、应用图标和安装器 |

## 本地开发

准备带分析依赖的 Python 3.12 x64 环境和 FFmpeg。将环境放在 poc/.venv，或用 TAB_PYTHON 指定 Python 可执行文件，再运行 [启动融合版.cmd](启动融合版.cmd)。开发界面地址为 [127.0.0.1:8771](http://127.0.0.1:8771/)。

完整分析还需要本机模型。CREMA 放在 poc/models/crema_chords.onnx，Basic Pitch 放在 app/nmp.onnx。Demucs 和 Beat This! 使用本机模型缓存。依赖锁定和模型自动下载还未接入。

## Windows 内测安装包

先用 [build-portable.ps1](packaging/build-portable.ps1) 的 -SourcePython 参数指定已配置的运行环境，再用 [build-desktop.ps1](packaging/build-desktop.ps1) 指定 WebView2 SDK、WebView2 安装程序和 Inno Setup 编译器。安装器生成在 dist。

桌面版启动后直接打开 DeTap 窗口。曲库、设置和缓存保存在安装目录旁的 DeTap Data 文件夹。

个人曲库、练习音视频、生成的安装包、模型权重和本机日志不随源码入库。公开发布前需核对第三方依赖与权重的分发条件，并在干净的 Windows x64 环境验证安装、完整分析、导出和覆盖升级。
