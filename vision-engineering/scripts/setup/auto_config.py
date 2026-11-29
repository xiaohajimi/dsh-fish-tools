#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动配置：探测硬件 → 挑选合适参数 → 写 config.json

设计原则（来自本项目实测）：
  · 显存决定能开几层（4GB 只能跑 Florence，8GB 才能 + 读字模型）
  · 内存决定能不能同时挂虚拟机
  · 图像最长边直接决定延迟 → 按显存保守给
  · 显存超过 85% 会崩（见 docs/踩坑记录.md #1）→ 预留余量

用法：
  python scripts/setup/auto_config.py            # 只打印建议
  python scripts/setup/auto_config.py --write    # 写入 config.json
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return p.stdout.strip()
    except Exception:
        return ""


def probe_gpu():
    """返回 [(名称, 显存MB)]，没有 GPU 返回 []"""
    out = run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    gpus = []
    for line in out.splitlines():
        if "," in line:
            name, mb = line.rsplit(",", 1)
            try:
                gpus.append((name.strip(), int(mb.strip())))
            except ValueError:
                pass
    return gpus


def probe_ram_gb():
    if os.name == "nt":
        # Win10/11 用 GlobalMemoryStatusEx（wmic 在新版 Windows 已被移除）
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            st = MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return round(st.ullTotalPhys / 1024 ** 3, 1)
        except Exception:
            pass
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    return round(int(line.split()[1]) / 1024 ** 2, 1)
    except Exception:
        pass
    return 0.0


def probe_cpu():
    return os.cpu_count() or 1


def probe_disk_gb(path):
    try:
        return round(shutil.disk_usage(path).free / 1024 ** 3, 1)
    except Exception:
        return 0.0


def decide(gpus, ram_gb, cores, disk_gb):
    """根据硬件挑配置；返回 (config, 说明列表)"""
    notes = []
    cfg = {
        "tiers": {},
        "capture": {"max_image_side": 640, "poll_interval_ms": 200,
                    "idle_frame_sec": 30, "buffer_sec": 600},
        "models": {"glm_port": 8101, "lmstudio_port": 1234,
                   "glm_ctx": 8192, "glm_ub": 2048},
        "limits": {"vram_warn_percent": 85, "thinking_for_text": False},
    }

    vram = max((mb for _, mb in gpus), default=0)
    cfg["hardware"] = {"gpus": [{"name": n, "vram_mb": m} for n, m in gpus],
                       "ram_gb": ram_gb, "cores": cores, "disk_free_gb": disk_gb}

    if vram == 0:
        cfg["tiers"] = {"pixel_diff": True, "florence": False, "glm": False,
                        "vm_control": True}
        notes.append("无 NVIDIA GPU：只开像素差分 + 虚拟机控制（不加载任何视觉模型）")
        return cfg, notes

    usable = vram * 0.85
    cfg["tiers"]["pixel_diff"] = True
    cfg["tiers"]["vm_control"] = True

    if usable >= 1500:                       # Florence 1481 MB
        cfg["tiers"]["florence"] = True
        notes.append("显存 %.0f MB ≥1500 → 开 Florence 快嘴层（1481 MB）" % usable)
    else:
        cfg["tiers"]["florence"] = False
        notes.append("显存不足 1500 MB → 关闭 Florence，只做像素差分")

    if usable >= 6300:                       # Florence + GLM ≈ 6300 MB
        cfg["tiers"]["glm"] = True
        notes.append("显存 %.0f MB ≥6300 → 快嘴 + 读字模型可同时驻留" % usable)
    elif usable >= 5000:                     # 只用 GLM
        cfg["tiers"]["glm"] = True
        cfg["tiers"]["florence"] = False
        notes.append("显存 %.0f MB 够 GLM 但不够两者同驻 → 只开读字层（关掉快嘴）" % usable)
    else:
        cfg["tiers"]["glm"] = False
        notes.append("显存不足 5000 MB → 关闭读字模型，只保留快嘴/差分")

    # 图像最长边：按显存保守给（token 数 ≈ (side/32)^2 × 系数）
    if vram >= 7000:
        cfg["capture"]["max_image_side"] = 640
    elif vram >= 4000:
        cfg["capture"]["max_image_side"] = 512
    else:
        cfg["capture"]["max_image_side"] = 384
    notes.append("图像最长边取 %d px（实测 640px 级约 271 token / 2.1 秒）"
                 % cfg["capture"]["max_image_side"])

    # 轮询间隔：核多可以快一点
    if cores >= 12:
        cfg["capture"]["poll_interval_ms"] = 120
    elif cores >= 8:
        cfg["capture"]["poll_interval_ms"] = 150
    else:
        cfg["capture"]["poll_interval_ms"] = 250
    notes.append("轮询间隔 %d ms（%d 核；截图 41ms + 取回 9ms + 差分 2ms）"
                 % (cfg["capture"]["poll_interval_ms"], cores))

    # 内存：够不够同时挂虚拟机
    if ram_gb >= 16:
        cfg["tiers"]["vm"] = True
        notes.append("内存 %.1f GB ≥16 → 可以同时挂虚拟机截图" % ram_gb)
    elif ram_gb >= 8:
        cfg["tiers"]["vm"] = True
        notes.append("内存 %.1f GB，能挂虚拟机但别同时加载两个模型" % ram_gb)
    else:
        cfg["tiers"]["vm"] = False
        notes.append("内存不足 8 GB → 建议不挂虚拟机，改用宿主窗口截图")

    # 磁盘：模型需要约 9 GB
    if disk_gb < 10:
        notes.append("⚠ 磁盘只剩 %.1f GB，模型需要约 9 GB" % disk_gb)

    # 读字阶段要不要开思考
    cfg["limits"]["thinking_for_text"] = False
    notes.append("读文字固定关思考（开思考实测 33-55 秒且常输出空）")

    return cfg, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="写入 config.json")
    a = ap.parse_args()

    gpus = probe_gpu()
    ram = probe_ram_gb()
    cores = probe_cpu()
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    disk = probe_disk_gb(here)

    print("   硬件探测：", flush=True)
    if gpus:
        for n, m in gpus:
            print("     GPU: %s ｜ %d MB" % (n, m), flush=True)
    else:
        print("     GPU: 未检测到 NVIDIA 显卡", flush=True)
    print("     内存: %.1f GB ｜ CPU: %d 核 ｜ 磁盘剩余: %.1f GB" % (ram, cores, disk), flush=True)

    cfg, notes = decide(gpus, ram, cores, disk)
    print("\n   自动选出的配置：", flush=True)
    for k, v in cfg["tiers"].items():
        print("     开启 %-10s : %s" % (k, "✓" if v else "✗"), flush=True)
    print("     图像最长边 : %d px" % cfg["capture"]["max_image_side"], flush=True)
    print("     轮询间隔   : %d ms" % cfg["capture"]["poll_interval_ms"], flush=True)
    print("\n   理由：", flush=True)
    for n in notes:
        print("     · " + n, flush=True)

    if a.write:
        p = os.path.join(here, "config.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        print("\n   已写入 %s" % p, flush=True)


if __name__ == "__main__":
    main()
