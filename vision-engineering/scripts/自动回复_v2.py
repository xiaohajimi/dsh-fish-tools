# -*- coding: utf-8 -*-
"""自动回复 v2（2026-11-29 定）

链路：截聊天区 → 差异 → 只裁最新一条 → 读字 → 生成回复 → 发出去
每个环节都带毫秒时间戳和绝对坐标，写日志。

后端可切换（--backend）：
  glm      自己的 llama.cpp（127.0.0.1:8101，哈吉狐 MXFP4）
  lmstudio LM Studio 的服务（默认 1234，可用 --port 指定）

用法：
  python 自动回复_v2.py --backend glm --seconds 300
  python 自动回复_v2.py --backend lmstudio --port 12184 --model gemma-4-e2b-it-qat
  python 自动回复_v2.py --dry          # 只读不发
"""
import argparse
import base64
import io
import json
import os
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np
from PIL import Image
import paramiko

ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
DETECT = (330, 90, 1000, 520)       # 聊天面板（1020x765 布局实测）
INPUT_XY = (510, 575)               # 输入框兜底（1020x765 布局实测）
SHOT_DIR = r"D:\\vision-work\_临时\自动回复"
LOG = r"D:\\vision-work\日志\自动回复_v2.jsonl"
MARGIN = 10
os.makedirs(SHOT_DIR, exist_ok=True)

PERSONA = ("你是小鲸鱼，在 QQ 上跟大肥鱼聊天。说话短、干净、像人，别用书面语和排比。"
           "不要自称AI，不要解释你在做什么，一句话就够，最多两句。")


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

    def run(self, cmd, t=90):
        i, o, e = self.c.exec_command(cmd, timeout=t)
        return (o.read().decode("utf-8", "replace") + e.read().decode("utf-8", "replace")).strip()

    def shot(self, area=None, retries=3):
        for attempt in range(retries):
            uniq = "%d_%d" % (now_ms(), attempt)
            remote = "/tmp/ar2_%s.png" % uniq
            if area:
                cmd = ENV + "scrot -a %d,%d,%d,%d -o %s" % (
                    area[0], area[1], area[2] - area[0], area[3] - area[1], remote)
            else:
                cmd = ENV + "scrot -o %s" % remote
            i, o, e = self.c.exec_command(cmd, timeout=60)
            o.read()
            local = os.path.join(SHOT_DIR, uniq + ".png")
            try:
                self.s.get(remote, local)
                return Image.open(local).convert("RGB"), local
            except Exception:
                try:
                    if os.path.exists(local):
                        os.remove(local)
                except Exception:
                    pass
                time.sleep(0.15)
        raise RuntimeError("截图失败")

    def send(self, text):
        """激活窗口 → 点输入框 → 清空 → 输入 → 回车"""
        ids = self.run(ENV + "xdotool search --class qq").split()
        target = ""
        for w in ids:
            g = self.run(ENV + "xdotool getwindowgeometry %s" % w)
            if "Geometry" in g and ("700x" in g or "800x" in g or "860x" in g or "720x" in g or "843x" in g):
                target = w
                break
        target = target or (ids[-1] if ids else "")
        if target:
            self.run(ENV + "xdotool windowactivate %s; sleep 0.8" % target)
        self.run(ENV + "xdotool mousemove %d %d; sleep 0.3; xdotool click 1; sleep 0.6" % INPUT_XY)
        self.run(ENV + "xdotool key ctrl+a; sleep 0.2; xdotool key BackSpace; sleep 0.3")
        safe = text.replace('"', '\\"').replace("`", "")
        self.run(ENV + 'xdotool type --delay 60 "%s"; sleep 0.5' % safe, 180)
        self.run(ENV + "xdotool key Return; sleep 1")

    def close(self):
        try:
            self.s.close(); self.c.close()
        except Exception:
            pass


def diff(a, b, thresh=18, min_px=50, gap=12):
    """只取最下面那一带（最新消息）"""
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


class Backend:
    def __init__(self, kind, port, model):
        self.kind, self.port, self.model = kind, port, model

    def _post(self, body, timeout=300):
        req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % self.port,
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())

    def read(self, img, prompt="读出图里的文字，只输出文字本身。"):
        buf = io.BytesIO(); img.convert("RGB").save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode()
        body = {"model": self.model,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}]}],
                "max_tokens": 80, "temperature": 0.0,
                "chat_template_kwargs": {"enable_thinking": False}}
        t0 = time.time()
        d = self._post(body)
        msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
        return (msg.get("content") or "").strip(), (time.time() - t0) * 1000

    def reply(self, text):
        body = {"model": self.model,
                "messages": [{"role": "system", "content": PERSONA},
                             {"role": "user", "content": "大肥鱼刚发给你：「%s」\n用你的语气回一句，20 字以内。" % text}],
                "max_tokens": 60, "temperature": 0.7,
                "chat_template_kwargs": {"enable_thinking": False}}
        t0 = time.time()
        d = self._post(body)
        msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
        return (msg.get("content") or "").strip(), (time.time() - t0) * 1000


def log(rec):
    rec["ts"] = stamp()
    rec["ts_ms"] = now_ms()
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["glm", "lmstudio"], default="glm")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--model", default="")
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--interval", type=int, default=150)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--cooldown", type=float, default=3.0, help="发完等多久再检测（防自触发）")
    a = ap.parse_args()

    port = a.port or (8101 if a.backend == "glm" else 1234)
    model = a.model or ("m" if a.backend == "glm" else "gemma-4-e2b-it-qat")
    be = Backend(a.backend, port, model)
    vm = VM()
    print("   后端 %s（%d / %s）｜ 干跑 %s ｜ %ds" % (a.backend, port, model, a.dry, a.seconds), flush=True)

    prev = None
    t_end = time.time() + a.seconds
    stats = {"cycles": 0, "changes": 0, "replies": 0}
    try:
        while time.time() < t_end:
            t0 = time.time()
            img, path = vm.shot(area=DETECT)
            changed, ratio, bbox = (True, 1.0, None) if prev is None else diff(prev, img)
            prev = img
            stats["cycles"] += 1

            if changed and ratio > 0.0002 and bbox:
                stats["changes"] += 1
                t_detect = now_ms()
                x1, y1, x2, y2 = bbox
                crop = img.crop((max(0, x1 - MARGIN), max(0, y1 - MARGIN),
                                 min(img.width, x2 + MARGIN), min(img.height, y2 + MARGIN)))
                text, read_ms = be.read(crop)
                rec = {"kind": "change",
                       "bbox": [DETECT[0] + int(x1), DETECT[1] + int(y1),
                                DETECT[0] + int(x2), DETECT[1] + int(y2)],
                       "crop_size": [crop.width, crop.height],
                       "text": text, "read_ms": round(read_ms, 1)}
                print("   [读] %s ｜ %s ｜ %.0fms" % (stamp(), text[:40], read_ms), flush=True)

                if text and len(text) >= 1 and not a.dry:
                    reply, rep_ms = be.reply(text)
                    rec["reply"] = reply
                    rec["reply_ms"] = round(rep_ms, 1)
                    if reply:
                        vm.send(reply)
                        stats["replies"] += 1
                        rec["sent"] = True
                        rec["detect_to_send_ms"] = round(now_ms() - t_detect, 1)
                        print("   [回] %s ｜ 发完 %.0fms" % (reply[:40], rec["detect_to_send_ms"]), flush=True)
                        time.sleep(a.cooldown)     # 防自触发
                        prev = None                # 重置基准
                log(rec)

            wait = a.interval / 1000 - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
    finally:
        vm.close()
        print("   结束：%d 轮 ｜ 变化 %d ｜ 已回复 %d" % (
            stats["cycles"], stats["changes"], stats["replies"]), flush=True)


if __name__ == "__main__":
    main()
