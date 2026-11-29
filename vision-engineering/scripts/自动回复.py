# -*- coding: utf-8 -*-
"""自动回复闭环：盯 QQ 聊天区 → 变化 → 哈吉狐读最新消息 → 生成回复 → 发出去

分两个用途（2026-11-29 大肥鱼定）：
  · 读字：关思考（2 秒）—— 只读出消息原文
  · 看图/转交：开思考 —— 需要理解画面或判断时

用法：
  python 自动回复.py --seconds 120          # 跑 2 分钟
  python 自动回复.py --dry                  # 只读不发（调试）
"""
import argparse
import base64
import io
import json
import os
import re
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np
from PIL import Image
import paramiko
import subprocess

PORT = 8101
VBM = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
VM = "DSH_Screen"
ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
ZONE = (640, 200, 1270, 900)          # 聊天面板（1920x1080）
INPUT_XY = (900, 915)
ENTER = ["1c", "9c"]
LOG = r"D:\\vision-work\日志\自动回复.jsonl"

PERSONA = ("你是小鲸鱼，在 QQ 上跟大肥鱼聊天。说话短、干净、像人，别用书面语和排比。"
           "不要自称AI，不要解释你在做什么，一句话就够，最多两句。")


def vm():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect("127.0.0.1", 2222, "dsh", "CHANGE_ME_VM_PASSWORD", timeout=25)
    s = c.open_sftp()
    return c, s


def grab(c, s):
    i, o, e = c.exec_command(ENV + "scrot -a %d,%d,%d,%d -o /tmp/ar.png"
                             % (ZONE[0], ZONE[1], ZONE[2] - ZONE[0], ZONE[3] - ZONE[1]), timeout=60)
    o.read()
    local = r"D:\\vision-work\_临时\_ar.png"
    s.get("/tmp/ar.png", local)
    return Image.open(local).convert("RGB")


def diff(a, b, thresh=18, min_px=50):
    """返回 (是否变化, 变化比例, bbox)"""
    if a.size != b.size:
        return True, 1.0, None
    ga = np.asarray(a.convert("L"), dtype=np.int16)
    gb = np.asarray(b.convert("L"), dtype=np.int16)
    mask = np.abs(ga - gb) > thresh
    n = int(mask.sum())
    if n < min_px:
        return False, float(mask.mean()), None
    ys, xs = np.where(mask)
    return True, float(mask.mean()), (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))


def glm(img, prompt, thinking=False, max_tokens=120):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode()
    body = {"model": "m",
            "messages": [{"role": "system", "content": PERSONA if not thinking else "你是眼睛，看清楚了再说。"},
                         {"role": "user", "content": [
                             {"type": "text", "text": prompt},
                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]}],
            "max_tokens": max_tokens, "temperature": 0.3}
    if not thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % PORT,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read().decode())
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    return (msg.get("content") or "").strip(), time.time() - t0


def glm_text(prompt, max_tokens=60):
    """纯文本回复（不带图，快）"""
    body = {"model": "m",
            "messages": [{"role": "system", "content": PERSONA},
                         {"role": "user", "content": prompt}],
            "max_tokens": max_tokens, "temperature": 0.7,
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % PORT,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read().decode())
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    return (msg.get("content") or "").strip(), time.time() - t0


def vbox(*a):
    subprocess.run([VBM, "controlvm", VM] + list(a), capture_output=True, text=True)


def send(c, text):
    run = lambda cmd, t=60: c.exec_command(cmd, timeout=t)[1].read()
    run(ENV + "xdotool mousemove %d %d; sleep 0.3; xdotool click 1; sleep 0.6" % INPUT_XY)
    try:
        text.encode("ascii")
        vbox("keyboardputstring", text)
    except Exception:
        b64 = base64.b64encode(text.encode("utf-8")).decode()
        run(ENV + "echo " + b64 + " | base64 -d > /tmp/ar_msg.txt; pkill xclip 2>/dev/null; "
                   "nohup xclip -selection clipboard -i /tmp/ar_msg.txt >/dev/null 2>&1 & sleep 1")
        # 中文走 xdotool type（已验证）
        safe = text.replace('"', '\\"')
        run(ENV + 'xdotool type --delay 60 "%s"' % safe, 120)
    time.sleep(0.5)
    vbox("keyboardputscancode", *ENTER)


def log(rec):
    rec["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--interval", type=int, default=150)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    c, s = vm()
    print("   已连接虚拟机，开始盯（%dms/轮）" % a.interval, flush=True)
    prev = None
    t_end = time.time() + a.seconds
    try:
        while time.time() < t_end:
            t0 = time.time()
            img = grab(c, s)
            changed, ratio, bbox = (True, 1.0, None) if prev is None else diff(prev, img)
            prev = img
            if changed and ratio > 0.0002:
                # 只裁变化区域（带边距）—— 大肥鱼 2026-11-29 定的做法
                if bbox:
                    x1, y1, x2, y2 = bbox
                    m = 24
                    x1, y1 = max(0, x1 - m), max(0, y1 - m)
                    x2, y2 = min(img.width, x2 + m), min(img.height, y2 + m)
                    bottom = img.crop((x1, y1, x2, y2))
                else:
                    w, h = img.size
                    bottom = img.crop((0, int(h * 0.55), w, h))
                read_prompt = ("这是 QQ 聊天的最后几条消息。只输出你能看到的**最新一条消息的原文**，遇到表情/emoji 就写[表情]，不要去描述它的形状，"
                               "不要解释、不要加引号。如果看不到文字，输出 无。")
                txt, dt1 = glm(bottom, read_prompt, thinking=False, max_tokens=80)
                print("   [读] %.1fs ｜ 变化 %.2f%% ｜ %s" % (dt1, ratio * 100, txt.replace("\n", " ")[:80]), flush=True)
                if txt and "无" not in txt[:2]:
                    reply_prompt = ("大肥鱼刚在 QQ 上发给你：「" + txt + "」\n"
                                    "用你的语气回一句，20 字以内，别解释。")
                    reply, dt2 = glm_text(reply_prompt, max_tokens=60)
                    reply = re.sub(r"^[\"'“”]+|[\"'“”]+$", "", reply.strip())
                    print("   [回] %.1fs ｜ %s" % (dt2, reply), flush=True)
                    if reply and not a.dry:
                        send(c, reply)
                        print("   [已发]", flush=True)
                    log({"read": txt, "reply": reply, "read_sec": round(dt1, 2),
                         "reply_sec": round(dt2, 2), "dry": a.dry})
            wait = a.interval / 1000 - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
    finally:
        s.close()
        c.close()


if __name__ == "__main__":
    main()
