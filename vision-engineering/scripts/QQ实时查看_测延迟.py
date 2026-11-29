# -*- coding: utf-8 -*-
"""虚拟机 QQ 实时查看 · 延迟测量（毫秒级）

测量项：
  capture_ms   虚拟机内 scrot 截图耗时（远端计时）
  fetch_ms     把图取回本机（sftp）
  diff_ms      和上一帧做像素差分
  cycle_ms     一轮总耗时
  detect_ms    从"画面发生变化"到"本进程识别出变化"的时间（轮询分辨率）

用法：
  python QQ实时查看_测延迟.py --seconds 30 --interval 300
  （interval 单位毫秒，越小越实时，但开销越大）
"""
import argparse
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np
from PIL import Image

import paramiko

HOST, PORT, USER, PW = "127.0.0.1", 2222, "dsh", "CHANGE_ME_VM_PASSWORD"
ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
SHOT_DIR = r"D:\\vision-work\_临时\qq_watch"
LOG = r"D:\\vision-work\日志\QQ实时查看.jsonl"
os.makedirs(SHOT_DIR, exist_ok=True)

# 只看聊天区（1920x1080 下 QQ 聊天面板的大致范围）
ZONE = (640, 200, 1270, 700)


class Vm:
    def __init__(self):
        self.c = paramiko.SSHClient()
        self.c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.c.connect(HOST, port=PORT, username=USER, password=PW, timeout=20)
        self.sftp = self.c.open_sftp()

    def grab(self, tag="w"):
        """返回 (PIL图, capture_ms, fetch_ms)"""
        remote = "/tmp/qv_%s.png" % tag
        t0 = time.time()
        # 只截聊天区（scrot -a x,y,w,h），比整屏快很多
        cmd = ENV + "scrot -a %d,%d,%d,%d -o %s" % (ZONE[0], ZONE[1], ZONE[2] - ZONE[0], ZONE[3] - ZONE[1], remote)
        i, o, e = self.c.exec_command(cmd, timeout=30)
        o.channel.recv_exit_status()
        t1 = time.time()
        local = os.path.join(SHOT_DIR, "f_%d.png" % int(time.time() * 1000))
        self.sftp.get(remote, local)
        t2 = time.time()
        img = Image.open(local).convert("RGB")
        try:
            os.remove(local)
        except Exception:
            pass
        return img, (t1 - t0) * 1000, (t2 - t1) * 1000

    def close(self):
        try:
            self.sftp.close()
            self.c.close()
        except Exception:
            pass


def diff(a, b, thresh=18, min_px=50):
    if a.size != b.size:
        return True, 1.0
    ga = np.asarray(a.convert("L"), dtype=np.int16)
    gb = np.asarray(b.convert("L"), dtype=np.int16)
    mask = np.abs(ga - gb) > thresh
    return bool(mask.sum() >= min_px), float(mask.mean())


def log(rec):
    rec["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--interval", type=int, default=300, help="毫秒")
    a = ap.parse_args()

    vm = Vm()
    print("   已连接虚拟机，开始盯聊天区（%d ms 一轮）" % a.interval, flush=True)
    prev = None
    t_end = time.time() + a.seconds
    stats = []
    changes = []
    try:
        while time.time() < t_end:
            t0 = time.time()
            img, cap_ms, fetch_ms = vm.grab()
            t1 = time.time()
            zone = img.crop(ZONE)
            changed, ratio = (True, 1.0) if prev is None else diff(prev, zone)
            t2 = time.time()
            prev = zone
            rec = {
                "capture_ms": round(cap_ms, 1),
                "fetch_ms": round(fetch_ms, 1),
                "diff_ms": round((t2 - t1) * 1000, 1),
                "cycle_ms": round((t2 - t0) * 1000, 1),
                "changed": changed,
                "ratio": round(ratio, 5),
            }
            stats.append(rec)
            if changed and rec["ratio"] > 0.0002:
                changes.append(rec)
                print("   ★ 变化 %.2f%% ｜ 截图 %.0f ms ｜ 取图 %.0f ms ｜ 周长 %.0f ms" % (
                    rec["ratio"] * 100, rec["capture_ms"], rec["fetch_ms"], rec["cycle_ms"]), flush=True)
            log(rec)
            wait = a.interval / 1000 - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
    finally:
        vm.close()

    if stats:
        cap = sorted(s["capture_ms"] for s in stats)
        fet = sorted(s["fetch_ms"] for s in stats)
        cyc = sorted(s["cycle_ms"] for s in stats)
        print("\n   === 延迟统计（%d 轮）===" % len(stats), flush=True)
        print("   截图 scrot    : 中位 %.0f ms ｜ 最小 %.0f ｜ 最大 %.0f" % (
            cap[len(cap) // 2], cap[0], cap[-1]), flush=True)
        print("   取回 sftp     : 中位 %.0f ms ｜ 最小 %.0f ｜ 最大 %.0f" % (
            fet[len(fet) // 2], fet[0], fet[-1]), flush=True)
        print("   单轮总耗时    : 中位 %.0f ms ｜ 最小 %.0f ｜ 最大 %.0f" % (
            cyc[len(cyc) // 2], cyc[0], cyc[-1]), flush=True)
        print("   变化次数      : %d" % len(changes), flush=True)


if __name__ == "__main__":
    main()
