# RosieCut · 自动剪辑

把 Fotor magic-edit 手机录屏一键剪成 babydance 短视频的第一部分（涂抹换装演示）。
镜头智能分段 → 删掉键盘/输入框的抬起落下动画和历史面板 → 涂抹/打字/生成等待分别定速 →
裁成 9:16、1080×1920、30fps、无音轨的成片。还能用**自然语言**说怎么剪、保存参数**预设**。

## 下载

到 [Releases 最新版](../../releases/latest) 下载，点了直接下：

- **macOS** — `RosieCut-mac.dmg`：打开后把 RosieCut 拖进 Applications。首次运行右键 → 打开。
- **Windows** — `RosieCut-Setup-<版本>-win-x64.exe`：双击安装（SmartScreen 拦截时点
  「更多信息 → 仍要运行」），装到当前用户、无需管理员权限，开始菜单里有 RosieCut，可正常卸载。

两个都未签名。

## 用法

1. 打开 RosieCut，选择手机录屏（`.mp4/.mov`）。
2. 选成片版本：**自然流**（默认）会把生成等待画面里的 fotor logo/进度条/百分比/文字整体去掉
   ——用等待前最后一帧编辑画面按实测系数原位压暗替换，明暗、构图、红色涂抹完全不变；
   **广告** 版保留原始等待画面。
3. 直接打字说人话调参数，例如「涂抹2秒、打字快一点、总时长15秒」，或从预设里选一套。
4. 点「开始剪辑」，成片输出在录屏同目录：自然流命名 `<原名>_part1.mp4`，
   广告版命名 `<原名>_part1_广告.mp4`（两版可先后各剪一次，互不覆盖）。

macOS 是原生窗口；Windows 打开后在默认浏览器里操作（本地服务，不联网）。
高级：填入 Anthropic API key 后自然语言解析走 Claude，理解更灵活（留空则用离线解析，不联网）。

**成片发糊？** 几乎都是录屏传到电脑时被压缩了：微信/QQ 直接「发视频」会把分辨率压掉一大截，
再放大到 1080×1920 就糊。请用「发送文件」传原录屏（或数据线/网盘/AirDrop）。剪辑日志里会显示
源分辨率，放大超过 1.15 倍时会明确警告。

## 它自动做了什么

1. **裁剪成 9:16**：检测照片在屏幕里的位置，推出和手动剪辑一致的裁剪框（顶部导航、底部
   Generate 按钮全部裁掉）。iPhone 录屏是可变帧率，全程按帧号对齐、用真实时间戳算时长。
2. **智能分割 + 清理**：切成「涂抹 / 打字 / 生成等待」段落；键盘抬起落下的滑动动画（含
   前后画面整体位移的过渡帧）、进入/退出生成时的压暗渐变帧、以及点开输入框时的
   Prompt History 面板画面全部删掉。
3. **分段定速**：涂抹每段固定输出时长、打字固定倍速、生成等待压成固定节拍；也可给一个总
   时长让涂抹段自动求速。最后一次生成之后的结果页自动丢弃。

## 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| 目标时长 | 空=自动 | 可选总时长（秒）；留空时每个涂抹段按固定节拍 |
| 涂抹段 | 1.67 | 每个涂抹镜头输出时长（≈00:00:01:20 @30fps） |
| 打字倍速 | 9 | 打字段固定加速倍数 |
| 等待节拍 | 0.8 | 每次生成等待压成多少秒 |
| 收尾 | 0.8 | 最后一次生成等待时长 |

命令行：`RosieCut --cli input.mp4 -o out.mp4 [--mode natural|ad] [--target 16] [--paint-sec 1.67] [--type-speed 9] [--wait-sec 0.8] [--last-wait-sec 0.8] [--plan-only]`

## 构建

安装包由 GitHub Actions 云端构建（`.github/workflows/build.yml`）：macOS 打 `.dmg`、
Windows 打 Inno Setup 安装包（`installer.iss`），推送 `v*` 标签即自动发布到 Releases。

本地（macOS）：`pip install -r requirements.txt pyinstaller pywebview pyobjc && pyinstaller --noconfirm RosieCut.spec`

## 依赖

`numpy · opencv-python-headless · imageio-ffmpeg`（ffmpeg 用 imageio-ffmpeg 自带二进制，无需另装）。
