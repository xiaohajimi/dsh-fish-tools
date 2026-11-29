# -*- coding: utf-8 -*-
"""QQ 监视器：只检测变化 + 裁图 + 写队列，不调模型（读字和回复由云端小鲸鱼做）

输出：
  D:\\大肥鱼专用\\_临时\\qq_queue\\<ts>.png      裁好的图（带坐标可反推）
  D:\\大肥鱼专用\\_临时\\qq_queue.jsonl          每条：ts/坐标/尺寸/图片路径/状态

用法：
  python QQ监视_入队.py --seconds 600          # 跑 10 分钟
  python QQ监视_入队.py --forever              # 常驻（配合计划任务）
"""
import argparse
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np
from PIL import Image
import paramiko

ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
DETECT = (330, 90, 1000, 520)       # 聊天面板（1020x765 布局实测）
QUEUE_DIR = r"D:\\vision-work\_临时\qq_queue"
QUEUE = r"D:\\vision-work\_临时\qq_queue.jsonl"
MARGIN = 10
KEEP_SEC = 1800                     # 队列图保留 30 分钟
os.makedirs(QUEUE_DIR, exist_ok=True)


def now_ms():
    return int(time.time() * 1000)


def stamp():
    t = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + ".%03d" % (int(t * 1000) % 1000)


class VM:
    def __init__(self):
        self.c = paramiko.SSHClient()
        self.c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.c.connect("127.0.0.1", 2222, "dsh", "CHANGE_ME_VM_PASSWORD", timeout=25)
        self.s = self.c.open_sftp()

    def shot(self, retries=3):
        for attempt in range(retries):
            uniq = "%d_%d" % (now_ms(), attempt)
            remote = "/tmp/qv_%s.png" % uniq
            cmd = ENV + "scrot -a %d,%d,%d,%d -o %s" % (
                DETECT[0], DETECT[1], DETECT[2] - DETECT[0], DETECT[3] - DETECT[1], remote)
            i, o, e = self.c.exec_command(cmd, timeout=60)
            o.read()
            local = os.path.join(QUEUE_DIR, "_tmp.png")
            try:
                self.s.get(remote, local)
                return Image.open(local).convert("RGB")
            except Exception:
                time.sleep(0.15)
        raise RuntimeError("截图失败")

    def close(self):
        try:
            self.s.close(); self.c.close()
        except Exception:
            pass


def diff(a, b, thresh=18, min_px=50, gap=12):
    if a.size != b.size:
        return True, 1.0, None
    ga = np.asarray(a.convert("L"), dtype=np.int16)
    gb = np.asarray(b.convert("L"), dtype=np.int16)
    mask = np.abs(ga - gb) > thresh
    if int(mask.sum()) < min_px:
        return False, float(mask.mean()), None
    rows = np.where(mask.any(axis=1))[0]
    if rows.size == 0:
        return False, float(mask.mean()), None
    bands, start, prev = [], int(rows[0]), int(rows[0])
    for r in rows[1:]:
        r = int(r)
        if r - prev > gap:
            bands.append((start, prev)); start = r
        prev = r
    bands.append((start, prev))
    y1, y2 = bands[-1]
    cols = np.where(mask[y1:y2 + 1].any(axis=0))[0]
    if cols.size == 0:
        return False, float(mask.mean()), None
    return True, float(mask.mean()), (int(cols.min()), y1, int(cols.max()) + 1, y2 + 1)


def cleanup():
    now = time.time()
    for f in os.listdir(QUEUE_DIR):
        p = os.path.join(QUEUE_DIR, f)
        try:
            if now - os.path.getmtime(p) > KEEP_SEC:
                os.remove(p)
        except Exception:
            pass


def enqueue(crop, bbox_abs, ratio):
    ts_ms = now_ms()
    name = "%d.png" % ts_ms
    path = os.path.join(QUEUE_DIR, name)
    crop.save(path)
    rec = {
        "ts": stamp(), "ts_ms": ts_ms, "ratio": round(ratio, 5),
        "bbox": bbox_abs, "crop_size": [crop.width, crop.height],
        "image": path, "status": "pending",
    }
    with open(QUEUE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--forever", action="store_true")
    ap.add_argument("--interval", type=int, default=150)
    a = ap.parse_args()

    vm = VM()
    prev = None
    t_end = time.time() + a.seconds if not a.forever else time.time() + 86400 * 365
    n_enq = 0
    print("   监视中（只入队，不调模型）｜ 间隔 %dms" % a.interval, flush=True)
    try:
        while time.time() < t_end:
            t0 = time.time()
            img = vm.shot()
            changed, ratio, bbox = (True, 1.0, None) if prev is None else diff(prev, img)
            prev = img
            if changed and ratio > 0.0002 and bbox:
                x1, y1, x2, y2 = bbox
                crop = img.crop((max(0, x1 - MARGIN), max(0, y1 - MARGIN),
                                 min(img.width, x2 + MARGIN), min(img.height, y2 + MARGIN)))
                rec = enqueue(crop, [DETECT[0] + x1, DETECT[1] + y1,
                                     DETECT[0] + x2, DETECT[1] + y2], ratio)
                n_enq += 1
                print("   入队 %s ｜ %dx%d ｜ bbox %s" % (
                    rec["ts"], crop.width, crop.height, rec["bbox"]), flush=True)
                time.sleep(2)          # 防同一变化重复入队
                prev = None
            cleanup()
            wait = a.interval / 1000 - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
    finally:
        vm.close()
        print("   结束，入队 %d 条" % n_enq, flush=True)


if __name__ == "__main__":
    main()
