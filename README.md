# PC 离开自动锁屏 (PC Monitor / Auto Lock)

通过笔记本摄像头判断人是否在电脑前，**连续无人超过 10 秒自动锁定 Windows**。
程序常驻系统托盘，登录后自动运行，不需要管理员权限。

## 目录结构

```
pc_monitor/
├─ pc_monitor.py              主程序(托盘 + 人脸检测 + 自动锁屏)
├─ settings_ui.py             中文设置面板(独立进程)
├─ screenshot.py              截图模块(多显示器整屏 + 摄像头叠加 + 自动清理)
├─ icon_gen.py                托盘图标生成(按状态换色, 无外部素材)
├─ config.json                配置
├─ requirements.txt           Python 依赖
├─ test_state_machine.py      状态机自测(合成画面, 不动真实摄像头)
├─ models/
│   └─ face_detection_yunet_2023mar.onnx   人脸检测模型 (YuNet, OpenCV Zoo)
├─ assets/                    各状态图标 png/ico
├─ logs/                      运行日志(pc_monitor.log, 运行时自动生成)
├─ start.bat                  启动(无控制台窗口)
├─ stop.bat                   停止
├─ selftest.bat               摄像头与人脸检测自检
├─ autostart.bat              开启/关闭登录自启(autostart.bat off = 关闭)
├─ PCMonitor.spec             PyInstaller 打包配置(自己打包时用)
├─ LICENSE                    MIT 许可
└─ .gitignore                 版本控制忽略规则
```

## 快速开始

### 方式一: 下载免安装版(推荐)

到 [Releases](../../releases) 下载 `PCMonitor.exe`, 双击运行即可, 目标机器无需安装 Python。

### 方式二: 从源码运行

1. 安装依赖: `pip install -r requirements.txt`
2. 双击 `start.bat`(或直接运行 `python pc_monitor.py`), 右下角托盘出现摄像头图标。
2. 右键托盘图标 → **摄像头自检（保存快照）**, 确认能看到人脸。
   快照保存在 `logs/selftest_frame.jpg`。
3. 右键托盘图标 → **开机自动运行**, 勾选后下次登录自动启动。
   也可以命令行: `python pc_monitor.py --install-autostart`。

## 设置面板

托盘右键 → **设置…**, 会另开一个中文设置窗口(独立进程, 不影响托盘运行)。

可调项:

| 分组 | 项目 |
| --- | --- |
| 锁定策略 | 无人持续多久后锁屏(秒)、锁定后冷却时间(秒)、启动宽限期(秒)、安全模式、锁屏通知 |
| 摄像头与检测 | 摄像头序号、抓取分辨率、人脸置信度阈值、检测间隔(ms)、NMS 阈值 |
| 防误锁保护 | 全黑判定亮度、无信号持续秒数、环境过暗不锁屏亮度、是否需键鼠静止及静止时长 |
| 系统与自启 | 开机(登录)后自动运行(直接写 HKCU\...\Run)、摄像头自检按钮 |
| 截图 | 总开关、无人/有人/锁屏时是否截图、是否叠加摄像头画面、定时截图间隔、保留天数、最多张数 |

点「保存并生效」后, **正在运行的托盘程序会自动热重载新配置, 不需要重启**;
修改摄像头序号/分辨率会自动重开摄像头, 修改置信度会自动重建检测器。

## 托盘菜单

| 菜单项 | 说明 |
| --- | --- |
| 状态行 | 当前状态 + 无人倒计时 + 画面亮度 + 帧率 |
| 立即锁定屏幕 | 手动触发一次锁屏 |
| 摄像头自检（保存快照） | 抓 30 帧测试, 判断摄像头是否出画面、能否识别人脸 |
| 立即截图 / 打开截图目录 | 手动截一张并保存 / 打开截图文件夹 |
| 安全模式（不真的锁屏） | 只弹提示不锁屏, 开会/演示时用 |
| 暂停监控 10 分钟 / 恢复监控 | 临时离开时不想被锁 |
| 开机自动运行 | 登录后自动启动(当前用户 HKCU\...\Run, 不需要管理员) |
| 打开日志目录 / 打开程序目录 | 排查问题 |
| 设置… | 打开设置面板(检测时间、阈值、开机自启等) |
| 退出 | 结束程序 |

## 托盘图标颜色

| 颜色 | 含义 |
| --- | --- |
| 绿色 | 检测到有人 |
| 橙色 | 未检测到人, 正在倒计时 |
| 灰色 | 摄像头无信号 / 环境过暗(此时**不会**锁屏) |
| 蓝色 | 已暂停监控 |
| 红色 | 刚执行了锁屏 |

## 判定逻辑

- 用 OpenCV DNN + YuNet 模型做人脸检测(每 150 ms 检测一次)。
- 检测到人脸 → 刷新计时器, 托盘变绿, 日志记录 `状态: 检测到有人`。
- 连续无脸且画面亮度足够 → 计时; 达到 `lock_after_seconds`(默认 10 秒)调用
  `LockWorkStation()` 锁定当前 Windows 会话。
- **保护规则**(避免误锁):
  - 画面几乎全黑(亮度 < 2)→ 判定为摄像头无信号/被遮挡, 只提示, 不锁屏。
  - 画面偏暗(亮度 < 12)→ 判定为环境过暗, 无法可靠判断, 不锁屏。
  - 锁定后有 60 秒冷却, 不会连续反复触发。
  - 启动后有 8 秒宽限期, 期间不判定。
- 摄像头画面偏暗时, 检测前会自动提亮再识别, 提高召回率。

## 配置(config.json)

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `lock_after_seconds` | 10.0 | 连续无人多久后锁定 |
| `camera_index` | 0 | 摄像头序号(笔记本自带摄像头一般是 0) |
| `detect_score` | 0.6 | 人脸置信度阈值(实测真实场景 0.2~0.7 均为 25/25 命中) |
| `detect_interval_ms` | 150 | 检测间隔 |
| `min_brightness` | 12.0 | 低于此亮度视为太暗, 不锁屏 |
| `black_threshold` | 2.0 | 低于此亮度视为无信号 |
| `black_seconds` | 5.0 | 无信号持续多久后提示 |
| `startup_grace_seconds` | 8.0 | 启动宽限期 |
| `lock_cooldown_seconds` | 60.0 | 锁定后冷却 |
| `require_idle` | false | 为 true 时还要求键盘鼠标静止才锁 |
| `idle_seconds` | 60.0 | 配合 require_idle 使用 |
| `dry_run_lock` | false | true = 只提示不真的锁屏 |
| `model_file` | YuNet onnx | 人脸检测模型 |
| `screenshot_enabled` | false | 截图总开关 |
| `screenshot_on_face` / `screenshot_on_noface` / `screenshot_on_lock` | true | 有人/无人/锁屏时是否截图(状态切换瞬间各一张) |
| `screenshot_interval_seconds` | 0 | 定时截图间隔(秒), 0 = 关闭 |
| `screenshot_dir` | shots | 截图保存目录(相对程序目录) |
| `screenshot_format` / `screenshot_quality` | jpg / 92 | 截图格式与 JPG 质量 |
| `screenshot_camera_overlay` | true | 是否把摄像头画面叠加到截图右下角 |
| `screenshot_retention_days` | 7 | 旧截图保留天数(0 = 不按天清理) |
| `screenshot_max_files` | 500 | 最多保留张数(0 = 不限量) |

## 截图说明

设置面板「截图」分组里打开 **启用截图** 即可(默认关闭)。

- **画面内容**: 整个虚拟桌面(所有显示器拼成一张, 例如 2560x2400), 右下角叠加当前摄像头画面
  并带绿色边框, 底部有一条信息栏(时间 + 触发原因)。
- **触发方式**:
  - 事件触发: 检测状态切到「有人」「无人」以及执行锁屏前各截一张(每次状态变化只截一次, 不刷屏)。
  - 定时触发: 按 `screenshot_interval_seconds` 周期性截图, 0 表示关闭。
- **保存位置**: 程序目录下 `shots/`, 文件名形如 `20261113_144559_noface.jpg`。
- **自动清理**: 每存一张就清一次 —— 先删掉超过保留天数的, 再把总数压到上限, 超限先删最旧的。
- 抓屏用 Win32 GDI 实现(不依赖 mss/Pillow), 打包成单文件 exe 不会多出依赖。
- 摄像头画面直接向检测线程索取同一帧, **不会**另开摄像头把画面瓜分。

## 摄像头自检说明

自检**不会与托盘程序抢摄像头**: 优先向正在运行的托盘程序索取一帧实时画面来检测,
结果与实际监控完全一致, 也不会把画面亮度拉低导致误判。

- 托盘程序在运行 → 自检显示「来源: 运行中的托盘程序实时画面」
- 托盘程序没运行 → 自检自己打开摄像头抓 30 帧(此时若同时有别的程序占用摄像头, 画面会被瓜分, 亮度可能掉一半)

> 早前版本的自检会自己再开一次摄像头, 与托盘程序争抢 DSHOW 设备,
> 导致抓到的画面亮度只有一半甚至检测不到人脸 —— 现已改为共享实时帧。

## 打包版 exe（release）

单文件可执行程序, 目标机器不需要装 Python:

```
dist_exe/PCMonitor.exe          主程序(托盘 + 检测 + 锁屏)
dist_exe/PCMonitor.exe --settings      打开设置面板
dist_exe/PCMonitor.exe --selftest      摄像头自检
dist_exe/PCMonitor.exe --stop          停止正在运行的实例
dist_exe/PCMonitor.exe --dry-run       安全模式(只提示不锁屏)
```

- exe 同目录会自动生成 `config.json`、`logs/`、`assets/`、`models/`, 都可以直接改。
- 内置的 YuNet 模型首次运行会释放到 `models/`, 可自行替换成别的模型文件。
- 「开机自动运行」在打包版会注册 **exe 自身**（而不是 pythonw + 脚本）。
- 打包版托盘里的「设置…」会用 `PCMonitor.exe --settings` 再起一个进程打开设置面板。

### 自己打包(可选)

仓库自带 `PCMonitor.spec`, 在项目根目录执行:

```powershell
pip install pyinstaller
pyinstaller PCMonitor.spec
```

产物为 `dist/PCMonitor.exe`(单文件、窗口模式, 已内置 YuNet 模型)。


## 命令行

```powershell
python pc_monitor.py                     # 托盘启动
python pc_monitor.py --selftest          # 摄像头自检
python pc_monitor.py --dry-run           # 安全模式启动(只提示不锁屏)
python pc_monitor.py --install-autostart # 注册登录自启
python pc_monitor.py --uninstall-autostart
python pc_monitor.py --stop              # 停止后台实例
python test_state_machine.py             # 状态机自测(合成画面)
```

## 常见问题

**画面全黑 / 检测不到人脸**
先看托盘状态行的“亮度”和“fps”:
- 亮度接近 0 → 摄像头被遮挡。Lenovo 笔记本检查机身上方 **ThinkShutter 物理滑盖**是否打开;
  还要确认 *设置 → 隐私和安全性 → 摄像头* 允许桌面应用访问。
- 亮度正常但识别人脸失败 → 确认人坐在摄像头正前方, 或把 `detect_score` 调到 0.4。

**想要真的锁屏但怕误锁**
先用 `--dry-run` 或托盘里的“安全模式”跑一段时间, 确认状态行显示正常后再关掉。

## 依赖

```powershell
pip install -r requirements.txt
```

- Python 3.10+ (开发环境为 3.14)
- `opencv-python`、`numpy`、`pillow`、`pystray`(`requirements.txt` 里有完整清单)
- 仅做 DNN 人脸推理、不需要 OpenCV 自带窗口时, 可换用 `opencv-python-headless`
