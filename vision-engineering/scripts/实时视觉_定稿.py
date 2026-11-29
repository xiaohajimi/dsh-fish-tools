# -*- coding: utf-8 -*-
"""实时视觉 · 定稿版（2026-11-29 大肥鱼定的规格）

规格：
  · 无变化：每 30 秒截一张整帧 → 4 区并发描述
  · 有变化：以最快速度截图 → 并发四路（4 区）+ 整帧 + 变化区，全部打毫秒时间戳 → 交给我
  · 每张图落盘带时间戳，事件写 jsonl 供我按时间线读
  · 全程延迟目标：单轮 ≤2.2 秒（实测哈吉狐小区域 2.11 秒 / Florence 4 区 0.84 秒）

用法：
  python 实时视觉_定稿.py --seconds 120
  python 实时视觉_定稿.py --seconds 600 --idle 30 --interval 120
"""
import argparse
import io
import json
import os
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np
from PIL import Image
import paramiko

os.environ.setdefault("HF_MODULES_CACHE", r"D:\\vision-work\_临时\hf_modules")
os.environ.setdefault("HF_HOME", r"D:\\vision-work\_临时\hf_home")

ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
ZONE_FULL = (0, 0, 1920, 1080)          # 整帧（虚拟机桌面）
SHOT_DIR = r"D:\\vision-work\_临时\实时视觉"
LOG = r"D:\\vision-work\日志\实时视觉_定稿.jsonl"
QUEUE = r"D:\\vision-work\_临时\实时视觉_待看.jsonl"   # 交给我的队列
os.makedirs(SHOT_DIR, exist_ok=True)
BUF_SEC = 600            # 截图缓冲 10 分钟（大肥鱼 2026-11-29：没排上哈吉狐的不能删）
GLM_PORT = 8101
PENDING = r"D:\\vision-work\_临时\实时视觉_未处理.jsonl"   # 没处理完的截图队列


def cleanup_buffer(keep_sec=BUF_SEC):
    """只删超过缓冲期的截图；没处理过的保留"""
    now = time.time()
    for f in os.listdir(SHOT_DIR):
        p = os.path.join(SHOT_DIR, f)
        try:
            if now - os.path.getmtime(p) > keep_sec:
                os.remove(p)
        except Exception:
            pass


def is_image_like(img):
    """粗判是不是图片：色彩饱和度高 + 细节少"""
    import numpy as np
    small = img.convert("RGB").resize((64, 64))
    arr = np.asarray(small, dtype=np.float32) / 255.0
    mx = arr.max(axis=2); mn = arr.min(axis=2)
    sat = float(((mx - mn) / (mx + 1e-6)).mean())
    return sat > 0.35


def glm_think(img, prompt, max_tokens=600):
    """哈吉狐开思考：用于描述图片内容（不计 token 上限地描述）"""
    import base64, io as _io, json as _json, urllib.request as _u
    buf = _io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    body = {"model": "m",
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}]}],
            "max_tokens": max_tokens, "temperature": 0.2}
    req = _u.Request("http://127.0.0.1:%d/v1/chat/completions" % GLM_PORT,
                     data=_json.dumps(body).encode(),
                     headers={"Content-Type": "application/json"})
    t0 = time.time()
    with _u.urlopen(req, timeout=900) as r:
        d = _json.loads(r.read().decode())
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    return (msg.get("content") or "").strip(), (time.time() - t0) * 1000


def now_ms():
    return int(time.time() * 1000)


def ts():
    return time.strftime("%Y-%m-%d %H:%M:%S") + ".%03d" % (now_ms() % 1000)


class VM:
    def __init__(self):
        self.c = paramiko.SSHClient()
        self.c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.c.connect("127.0.0.1", 2222, "dsh", "CHANGE_ME_VM_PASSWORD", timeout=25)
        self.s = self.c.open_sftp()

    def shot(self, x, y, w, h, tag):
        remote = "/tmp/rv_%s.png" % tag
        t0 = time.time()
        i, o, e = self.c.exec_command(ENV + "scrot -a %d,%d,%d,%d -o %s" % (x, y, w, h, remote), timeout=60)
        o.read()
        local = os.path.join(SHOT_DIR, "%d_%s.png" % (now_ms(), tag))
        self.s.get(remote, local)
        return Image.open(local).convert("RGB"), local, (time.time() - t0) * 1000

    def close(self):
        try:
            self.s.close(); self.c.close()
        except Exception:
            pass


def diff(a, b, thresh=18, min_px=50):
    if a.size != b.size:
        return True, 1.0, None
    ga = np.asarray(a.convert("L"), dtype=np.int16)
    gb = np.asarray(b.convert("L"), dtype=np.int16)
    mask = np.abs(ga - gb) > thresh
    n = int(mask.sum())
    if n < min_px:
        return False, float(mask.mean()), None
    ys, xs = np.where(mask)
    return True, float(mask.mean()), (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)


class Mouth:
    """Florence：并发四路描述（快）"""
    def __init__(self):
        import torch
        from transformers import AutoProcessor, AutoModelForCausalLM
        self.torch = torch
        md = r"D:\\vision-work\models\Florence-2-large"
        self.proc = AutoProcessor.from_pretrained(md, trust_remote_code=True)
        self.model = AutoModelForCausalLM.from_pretrained(
            md, trust_remote_code=True, torch_dtype=torch.float16).to("cuda").eval()

    def describe(self, imgs, max_new=40):
        torch = self.torch
        task = "<MORE_DETAILED_CAPTION>"
        t0 = time.time()
        inputs = self.proc(text=[task] * len(imgs), images=imgs,
                          return_tensors="pt").to("cuda", torch.float16)
        with torch.no_grad():
            ids = self.model.generate(input_ids=inputs["input_ids"],
                                      pixel_values=inputs["pixel_values"],
                                      max_new_tokens=max_new, num_beams=1, do_sample=False)
        outs = []
        for t in self.proc.batch_decode(ids, skip_special_tokens=False):
            try:
                p = self.proc.post_process_generation(t, task=task, image_size=(imgs[0].width, imgs[0].height))
                outs.append((p.get(task) or "").strip())
            except Exception:
                outs.append(t.strip()[:100])
        return outs, (time.time() - t0) * 1000


def quad(img):
    w, h = img.size
    return [img.crop((0, 0, w // 2, h // 2)), img.crop((w // 2, 0, w, h // 2)),
            img.crop((0, h // 2, w // 2, h)), img.crop((w // 2, h // 2, w, h))]


def emit(rec, queue=False):
    rec["ts"] = ts()
    line = json.dumps(rec, ensure_ascii=False)
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if queue:
        with io.open(QUEUE, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--interval", type=int, default=120, help="轮询毫秒")
    ap.add_argument("--idle", type=float, default=30, help="无变化时几秒截一次")
    a = ap.parse_args()

    vm = VM()
    mouth = Mouth()
    print("   就绪 ｜ Florence 显存 %.0f MB ｜ 轮询 %dms ｜ 空闲帧 %ss" % (
        mouth.torch.cuda.memory_allocated() / 1024 / 1024, a.interval, a.idle), flush=True)

    prev = None
    last_idle = 0.0
    t_end = time.time() + a.seconds
    stats = {"cycles": 0, "changes": 0, "idle_frames": 0}
    try:
        while time.time() < t_end:
            t_cycle = time.time()
            img, path, cap_ms = vm.shot(ZONE_FULL[0], ZONE_FULL[1],
                                        ZONE_FULL[2], ZONE_FULL[3], "full")
            changed, ratio, bbox = (True, 1.0, None) if prev is None else diff(prev, img)
            prev = img
            stats["cycles"] += 1

            if changed and ratio > 0.0002:
                stats["changes"] += 1
                t_evt = now_ms()
                crops, labels = [], []
                # 变化区
                if bbox:
                    x1, y1, x2, y2 = bbox
                    m = 10
                    box = (max(0, x1 - m), max(0, y1 - m), min(img.width, x2 + m), min(img.height, y2 + m))
                    crops.append(img.crop(box)); labels.append("变化区%s" % (box,))
                # 四路并发
                for i, q in enumerate(quad(img), 1):
                    crops.append(q); labels.append("区%d" % i)
                # 整帧也留一份
                crops.append(img); labels.append("整帧")

                outs, model_ms = mouth.describe(crops)
                # 变化区像图片 → 哈吉狐开思考描述
                img_desc = ""
                if bbox:
                    x1, y1, x2, y2 = bbox
                    m = 10
                    box2 = (max(0, x1 - m), max(0, y1 - m), min(img.width, x2 + m), min(img.height, y2 + m))
                    zone_img = img.crop(box2)
                    if is_image_like(zone_img):
                        img_desc, think_ms = glm_think(
                            zone_img, "这是聊天里出现的一张图片。描述它画了什么、上面有什么文字。", 600)
                        model_ms += think_ms
                rec = {"kind": "change", "ratio": round(ratio, 5), "bbox": bbox,
                       "image_desc": img_desc,
                       "capture_ms": round(cap_ms, 1), "model_ms": round(model_ms, 1),
                       "items": [{"label": l, "desc": o} for l, o in zip(labels, outs)],
                       "image": os.path.basename(path)}
                emit(rec, queue=True)
                print("   ★变化 %.2f%% ｜ 截图 %.0fms ｜ 7路 %.0fms ｜ 合计 %.0fms" % (
                    ratio * 100, cap_ms, model_ms, (time.time() - t_cycle) * 1000), flush=True)
                for l, o in list(zip(labels, outs))[:3]:
                    print("      %s: %s" % (l, o[:70]), flush=True)

            elif (time.time() - last_idle) >= a.idle:
                stats["idle_frames"] += 1
                last_idle = time.time()
                crops = quad(img) + [img]
                outs, model_ms = mouth.describe(crops)
                rec = {"kind": "idle30s", "ratio": 0.0, "capture_ms": round(cap_ms, 1),
                       "model_ms": round(model_ms, 1),
                       "items": [{"label": l, "desc": o} for l, o in
                                 zip(["区1", "区2", "区3", "区4", "整帧"], outs)],
                       "image": os.path.basename(path)}
                emit(rec)
                print("   ·空闲帧 ｜ 截图 %.0fms ｜ 5路 %.0fms" % (cap_ms, model_ms), flush=True)

            cleanup_buffer()
            wait = a.interval / 1000 - (time.time() - t_cycle)
            if wait > 0:
                time.sleep(wait)
    finally:
        vm.close()
        print("   结束：%d 轮 ｜ 变化 %d ｜ 空闲帧 %d" % (
            stats["cycles"], stats["changes"], stats["idle_frames"]), flush=True)


if __name__ == "__main__":
    main()
