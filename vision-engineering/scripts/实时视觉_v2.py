# -*- coding: utf-8 -*-
"""实时视觉 · 定稿版 v2（2026-11-29 晚定）

规格（大肥鱼定）：
  · 无变化：每 30 秒截一张整帧 → 4 区并发描述
  · 有变化：以最快速度截图 → 只裁变化区（边距 10px）→ 哈吉狐读文字（关思考）
  · 每条事件必须带：毫秒时间戳 + 精准坐标（整帧坐标系 + 裁剪框）
  · 变化区若像图片 → 哈吉狐开思考描述
  · 截图缓冲 10 分钟（没排上模型的不能删）

实测依据：
  哈吉狐读 90x44 裁剪块 首字 0.35s 读准中文；630x315 要 2.1s
  E2B 98ms 但中文读错 → 读字用哈吉狐，感知用差分/Florence
"""
import argparse
import base64
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np
from PIL import Image
import paramiko

ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
FULL = (0, 0, 1920, 1080)                 # 整帧（虚拟机桌面）
DETECT = (620, 190, 1290, 720)            # 检测区域：QQ 聊天面板（只截这块，41ms）
SHOT_DIR = r"D:\\vision-work\_临时\实时视觉"
LOG = r"D:\\vision-work\日志\实时视觉_v2.jsonl"
QUEUE = r"D:\\vision-work\_临时\实时视觉_待看.jsonl"
GLM_PORT = 8101
BUF_SEC = 600                             # 截图缓冲 10 分钟
MARGIN = 10                               # 裁剪边距（只留变化区）
os.makedirs(SHOT_DIR, exist_ok=True)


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

    def shot(self, tag="full", area=None, retries=3):
        """截图取回；scrot 写完再取，失败重试（避免读到写一半的 PNG）"""
        last = None
        for attempt in range(retries):
            t0 = time.time()
            uniq = "%d_%d" % (now_ms(), attempt)     # 每次唯一，避免覆盖竞态
            remote = "/tmp/rv2_%s_%s.png" % (tag, uniq)
            if area:
                cmd = ENV + "scrot -a %d,%d,%d,%d -o %s" % (
                    area[0], area[1], area[2] - area[0], area[3] - area[1], remote)
            else:
                cmd = ENV + "scrot -o %s" % remote
            i, o, e = self.c.exec_command(cmd, timeout=60)
            o.read()
            local = os.path.join(SHOT_DIR, "%s_%s.png" % (uniq, tag))
            try:
                self.s.get(remote, local)
                img = Image.open(local).convert("RGB")   # 这里才会真正解码，坏了会抛异常
                return img, local, (time.time() - t0) * 1000
            except Exception as ex:
                last = ex
                try:
                    if os.path.exists(local):
                        os.remove(local)
                except Exception:
                    pass
                time.sleep(0.15)
        raise RuntimeError("截图连续 %d 次失败: %s" % (retries, last))

    def close(self):
        try:
            self.s.close(); self.c.close()
        except Exception:
            pass


def diff(a, b, thresh=18, min_px=50, bottom_only=True, gap=12):
    """返回 (变化?, 比例, bbox)

    bottom_only=True：多块变化时只取「最下面那一块」（聊天里就是最新消息）
    做法：行投影找连续变化带，取最后一带的水平范围
    """
    if a.size != b.size:
        return True, 1.0, None
    ga = np.asarray(a.convert("L"), dtype=np.int16)
    gb = np.asarray(b.convert("L"), dtype=np.int16)
    mask = np.abs(ga - gb) > thresh
    n = int(mask.sum())
    if n < min_px:
        return False, float(mask.mean()), None

    if not bottom_only:
        ys, xs = np.where(mask)
        return True, float(mask.mean()), (int(xs.min()), int(ys.min()),
                                          int(xs.max()) + 1, int(ys.max()) + 1)

    rows = np.where(mask.any(axis=1))[0]
    if rows.size == 0:
        return False, float(mask.mean()), None
    # 按行把变化分成带（间隔 > gap 视为新的一带）
    bands = []
    start = prev = int(rows[0])
    for r in rows[1:]:
        r = int(r)
        if r - prev > gap:
            bands.append((start, prev))
            start = r
        prev = r
    bands.append((start, prev))

    y1, y2 = bands[-1]          # 最下面那一带
    sub = mask[y1:y2 + 1]
    cols = np.where(sub.any(axis=0))[0]
    if cols.size == 0:
        return False, float(mask.mean()), None
    return True, float(mask.mean()), (int(cols.min()), y1, int(cols.max()) + 1, y2 + 1)


def glm(img, prompt, thinking=False, max_tokens=120):
    """哈吉狐：关思考读字（快），开思考描述图片"""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    body = {"model": "m",
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}]}],
            "max_tokens": max_tokens, "temperature": 0.0}
    if not thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    import urllib.request
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % GLM_PORT,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read().decode())
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    return (msg.get("content") or "").strip(), (time.time() - t0) * 1000


def is_image_like(img):
    small = img.convert("RGB").resize((64, 64))
    arr = np.asarray(small, dtype=np.float32) / 255.0
    mx = arr.max(axis=2); mn = arr.min(axis=2)
    return float(((mx - mn) / (mx + 1e-6)).mean()) > 0.35


def cleanup():
    now = time.time()
    for f in os.listdir(SHOT_DIR):
        p = os.path.join(SHOT_DIR, f)
        try:
            if now - os.path.getmtime(p) > BUF_SEC:
                os.remove(p)
        except Exception:
            pass


def emit(rec, queue=False):
    rec["ts"] = stamp()
    rec["ts_ms"] = now_ms()
    line = json.dumps(rec, ensure_ascii=False)
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if queue:
        with io.open(QUEUE, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--interval", type=int, default=150)
    ap.add_argument("--idle", type=float, default=30)
    a = ap.parse_args()

    vm = VM()
    print("   就绪 ｜ 变化→裁剪→哈吉狐读字 ｜ 轮询 %dms ｜ 空闲 %ss" % (a.interval, a.idle), flush=True)

    prev = None
    last_idle = 0.0
    t_end = time.time() + a.seconds
    stats = {"cycles": 0, "changes": 0, "reads": 0}
    try:
        while time.time() < t_end:
            t0 = time.time()
            img, path, cap_ms = vm.shot(area=DETECT)
            changed, ratio, bbox = (True, 1.0, None) if prev is None else diff(prev, img)
            prev = img
            stats["cycles"] += 1

            if changed and ratio > 0.0002 and bbox:
                t_change = now_ms()
                stats["changes"] += 1
                x1, y1, x2, y2 = bbox
                # 检测图是 DETECT 区域 → 换算回整帧绝对坐标
                ox, oy = DETECT[0], DETECT[1]
                abs_x1, abs_y1 = ox + x1, oy + y1
                abs_x2, abs_y2 = ox + x2, oy + y2
                crop_box = (max(0, x1 - MARGIN), max(0, y1 - MARGIN),
                            min(img.width, x2 + MARGIN), min(img.height, y2 + MARGIN))
                abs_crop_box = [max(0, abs_x1 - MARGIN), max(0, abs_y1 - MARGIN),
                                abs_x2 + MARGIN, abs_y2 + MARGIN]
                crop = img.crop(crop_box)
                text, read_ms = glm(crop, "读出图里的文字，只输出文字本身。", thinking=False, max_tokens=80)
                img_desc = ""
                if is_image_like(crop) and (not text or crop.width * crop.height > 20000):
                    img_desc, d_ms = glm(crop, "描述这张图里画的是什么。", thinking=True, max_tokens=400)
                    read_ms += d_ms
                stats["reads"] += 1
                rec = {
                    "kind": "change",
                    "ratio": round(ratio, 5),
                    # 坐标：整帧坐标系（左上-右下）
                    "bbox": [int(abs_x1), int(abs_y1), int(abs_x2), int(abs_y2)],
                    "crop_box": [int(v) for v in abs_crop_box],
                    "crop_size": [crop.width, crop.height],
                    "text": text,
                    "image_desc": img_desc,
                    "capture_ms": round(cap_ms, 1),
                    "read_ms": round(read_ms, 1),
                    "detect_to_read_ms": round((time.time() * 1000) - t_change, 1),
                    "image": os.path.basename(path),
                }
                emit(rec, queue=True)
                print("   ★ %s ｜ 坐标 %s ｜ %dx%d ｜ 读 %.0fms ｜ %s" % (
                    rec["ts"], crop_box, crop.width, crop.height, read_ms,
                    (text or img_desc)[:60].replace("\n", " ")), flush=True)

            elif (time.time() - last_idle) >= a.idle:
                last_idle = time.time()
                w, h = img.size
                quads = [img.crop((0, 0, w // 2, h // 2)), img.crop((w // 2, 0, w, h // 2)),
                         img.crop((0, h // 2, w // 2, h)), img.crop((w // 2, h // 2, w, h))]
                rec = {"kind": "idle30s", "capture_ms": round(cap_ms, 1),
                       "zones": [[0, 0, w // 2, h // 2], [w // 2, 0, w, h // 2],
                                 [0, h // 2, w // 2, h], [w // 2, h // 2, w, h]],
                       "image": os.path.basename(path)}
                emit(rec)
                print("   · 空闲帧 %s ｜ 截图 %.0fms" % (rec["ts"], cap_ms), flush=True)

            cleanup()
            wait = a.interval / 1000 - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
    finally:
        vm.close()
        print("   结束：%d 轮 ｜ 变化 %d ｜ 读字 %d" % (stats["cycles"], stats["changes"], stats["reads"]), flush=True)


if __name__ == "__main__":
    main()
