# 视觉工程（Vision Engineering）· 把屏幕变成数据流

> 一个"分层眼睛"的工程实现：便宜的层每秒都在看，贵的层只在需要时介入。
> 所有数字都是同一台机器实测，不是估算。

## 这是什么

给 AI 装上"看屏幕"的能力，并且**控制成本**：

```
第 0 层  像素差分           2 ms     判断"变没变"，零模型成本
第 1 层  Florence-2-large   0.2 秒/区 判断"变化的是什么"，4 区一次前向
第 2 层  哈吉狐/GLM-4.6V    0.3-2.1 秒 读出精确文字（只读变化区）
第 3 层  开思考模式         3-8 秒   描述图片内容、需要判断时
```

实测延迟链：

```
变化检测（120ms 轮询 + 41ms 截图 + 2ms 差分）   ≈ 160 ms
+ Florence 单块描述                            ≈ 440 ms  → 知道"变了、大概是什么"
+ 哈吉狐读精确文字区                            ≈ 2.5 秒  → 拿到消息原文
+ 开思考描述图片                                ≈ 3-8 秒  → 看懂图里画的什么
```

## 关键结论（都是实测打出来的）

### 1. 延迟几乎全在"图像 token 数"，不在模型大小

| 图像最长边 | 图像 token | 总耗时 |
|---|---|---|
| 320 px | 94 | 2.2 秒 |
| 512 px | 215 | 2.8 秒 |
| **630×315（小区域）** | 271 | **2.1 秒** |
| 1024 px | 868 | 11.2 秒 |
| 1400 px | 1567 | 18.5 秒 |

**结论：只截变化区域（常常 130×55 这种），读取就是 0.2-0.3 秒。截整屏是 10 倍代价。**

### 2. "双路并发"在一张 GPU 上是负优化

```
单实例 batch 4 区      → 550 ms   （同一次前向，这才是真并行）
单实例 batch 2 区      → 400 ms
单实例 单区            → 280 ms
双实例 双线程          → 1145-1390 ms  ← 反而慢 2 倍
```

原因：两个 CUDA 上下文抢同一块 GPU + Python GIL，实际串行还多一次上下文切换。

**要并行就 batch，不要开线程。**

### 3. 思考模式：读字关掉，看图打开

```
关思考（enable_thinking=false）  2.11 秒 / 小区域，输出规整
开思考                          33-55 秒，且经常把 token 全烧在 reasoning 里、正文空
```

## 目录结构

```
scripts/
  实时视觉_定稿.py        定稿版采集器：无变化 30 秒一帧，有变化并发四路+变化区，全部打毫秒时间戳
  快嘴_测速.py            Florence 单图/4 区测速
  快嘴_双路并发测速.py    双实例并发 vs batch 的对照实验（结论：别用双实例）
  QQ实时查看_测延迟.py    只截聊天区，测 scrot/sftp/差分各环节毫秒
  自动回复.py             检测→读→生成回复→发送 的闭环雏形
  眼睛.py                 窗口截图 + 视觉模型读屏（--hwnd / --shot-only）
  眼睛_协议.py            STATE|/EVENT| 输出协议 + 解析 + 日志
  虚拟机_QQ发送.py        ASCII 走 VBox 键盘注入，中文走 xdotool type
  手.ps1                  鼠标键盘注入（PowerShell，绕过 Python 注入被系统挡的问题）
  双轨_运行.py            双轨视频理解流水线（另见 docs/规格.md）
docs/
  规格.md                 双轨 + 四区 + 实时视觉的完整规格
  踩坑记录.md             12 个设计层的坑，全部带日期/数字/复现
  故障记录.md             运行时炸掉的问题（抓图竞态/坐标漂移/续传损坏/端口漂移…）
  给别的AI的警告.md       不要动什么、为什么、动了会怎样
```

## 自动补齐工具链（两条命令搞定）

```bash
# 1) 环境自检：缺什么、装什么、模型在不在
python scripts/setup/check_env.py
python scripts/setup/check_env.py --install     # 缺的 pip 包自动装（torch 除外，见下）
python scripts/setup/check_env.py --models      # 只看模型文件

# 2) 按硬件自动挑配置，写 config.json
python scripts/setup/auto_config.py            # 只看建议
python scripts/setup/auto_config.py --write    # 写入 config.json
```

`auto_config.py` 会探测 GPU 显存 / 内存 / CPU 核数 / 磁盘，然后自动决定：

| 探测到的显存 | 自动开启的层 | 图像最长边 | 轮询间隔 |
|---|---|---|---|
| 无 NVIDIA GPU | 只有像素差分 + 虚拟机控制 | — | — |
| < 1500 MB | 差分（关 Florence） | 384 px | 250 ms |
| ≥ 1500 MB | + Florence 快嘴 | 512 px | 150-250 ms |
| ≥ 5000 MB | 只开读字模型（关快嘴，避免同驻 OOM） | 512 px | 150 ms |
| ≥ 6300 MB | 快嘴 + 读字同时 | 640 px | 120 ms |

同时会检查：内存 ≥16 GB 才建议挂虚拟机、磁盘 <10 GB 会警告、读字一律关思考。

**torch 不自动装**：pip 默认会装成 CPU 版，把 CUDA 版覆盖掉（见踩坑记录 #11）。手动装：

```bash
pip uninstall -y torch torchvision
pip install torch==2.7.0 torchvision==0.22.0 --index-url https://download.pytorch.org/whl/cu128
```

### 模型放哪

默认找项目下 `models/`，也可以直接改 `config.json` 里的 `models.*` 指向已有目录。
国内下载用镜像：`set HF_ENDPOINT=https://hf-mirror.com`（HF 直连经常不通）。

## 快速开始

```bash
pip install -r requirements.txt
# 1) 测 Florence 速度
python scripts/快嘴_测速.py
# 2) 测你机器上"截一张图+取回"的真实毫秒
python scripts/QQ实时查看_测延迟.py --seconds 10 --interval 100
# 3) 跑定稿版（无变化 30 秒一帧，有变化四路并发）
python scripts/实时视觉_定稿.py --seconds 120 --idle 30
```

## 运行需要的最低配置（实测，不是估计）

### 显存（VRAM）

| 组件 | 需要显存 | 说明 |
|---|---|---|
| Florence-2-large（快嘴） | **1,481 MB** | fp16，加载 12-15 秒 |
| GLM-4.6V-Flash MXFP4（读字/看图） | **约 4,800 MB** | 含 mmproj F16 |
| 两者同时驻留 | **约 6,300 MB** | 6 GB 卡会 OOM，需要 8 GB |
| 只跑 Florence 一条 | **1,500 MB** | 4 GB 卡可以 |

```
最低：4 GB 显存（只跑 Florence 快嘴层）
推荐：8 GB 显存（快嘴 + 读字模型同时在）
禁止：长期跑超过显存 85%（超过会 BSOD，见 docs/踩坑记录.md #1）
```

### 系统内存（RAM）

| 场景 | 需要内存 |
|---|---|
| 只跑像素差分 + 截图 | 1 GB |
| Florence 单模型 | **4 GB**（含 CUDA 运行时） |
| Florence + GLM 同时 | **8 GB** |
| 再加虚拟机（Windows host 里跑 Linux VM 截图） | **12 GB 起**，推荐 16 GB |

```
最低：8 GB（宿主机，跑单模型视觉链路）
推荐：16 GB（同时挂虚拟机 + 两个视觉模型）
实测基线机器：23.8 GB
```

### 磁盘

| 内容 | 占用 |
|---|---|
| Florence-2-large | 1.5 GB |
| GLM-4.6V-Flash MXFP4 + mmproj | 6.5 GB |
| 截图缓冲（10 分钟） | 约 200-500 MB |
| **合计** | **约 9 GB** |

### CPU

```
最低：4 核（scrot + sftp + 差分是轻活）
推荐：8 核以上（截图和模型加载不会互相拖）
实测基线机器：24 核
```

### 一句话版本

```
最少：4 核 CPU / 8 GB 内存 / 4 GB 显存 / 10 GB 磁盘  → 只能跑"感知变化"这一层
完整：8 核 CPU / 16 GB 内存 / 8 GB 显存 / 10 GB 磁盘 → 快嘴 + 读字 + 虚拟机截图全链路
```
## 硬件基线（本机实测）

```
RTX 5070 Laptop 8 GB ｜ 24 核 ｜ 23.8 GB RAM
Florence-2-large：显存 1481 MB，加载 12-15 秒
GLM-4.6V-Flash MXFP4：显存约 4.8 GB，67.13 tok/s
```

显存纪律：**长期跑不超过 85%**。超过会触发驱动级崩溃（见踩坑记录 #1）。

## 许可

MIT
