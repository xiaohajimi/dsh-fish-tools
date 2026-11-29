# -*- coding: utf-8 -*-
"""眼睛服务：把「看一个窗口」变成一次函数调用（哈吉狐当眼睛）

用法（命令行）：
  python 眼睛.py --window "QQ" --q "屏幕上有几条未读消息？分别是谁发的？"
  python 眼睛.py --window "QQ" --q "..." --region 0,0,800,600     # 只框一块
  python 眼睛.py --image C:\\path\\shot.png --q "..."             # 直接看文件
  python 眼睛.py --window "QQ" --shot-only                        # 只截图，不看

设计：
  · 服务常驻：llama-server 端口 8101（MXFP4，ctx 8192，单槽），首次调用自动拉起
  · 截图：优先 PrintWindow（被遮挡也能抓），失败退回 BitBlt
  · 缩放：默认宽 1280（够认清界面文字；不要降到 640，会看不清小字）
  · 与双轨流水线互斥：GPU 被占时直接报错，不抢显存

注意：本服务占 GPU。跑双轨流水线时必须先停它，反之亦然。
"""
import argparse
import base64
import ctypes
import io
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from PIL import Image

import importlib.util as _ilu
_spec = _ilu.spec_from_file_location('eye_proto', r'D:\\vision-work\脚本\眼睛_协议.py')
eye_proto = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(eye_proto)

EXE = r"D:\llama-build\build-120a\bin\Release\llama-server.exe"
GLM = r"D:\\vision-work\models\哈吉狐量化\glm-4.6v-flash-mxfp4.gguf"
MM = r"C:\\Users\\YOURNAME\models\glm-4.6v-flash\mmproj-F16.gguf"
PORT = 8101
SHOT_DIR = r"D:\\vision-work\_临时\眼睛"


# ---------- 窗口截图 ----------
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32


def find_window(title_part):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if title_part in buf.value:
            found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found


def shot_window(hwnd, region=None):
    rect = ctypes.wintypes.RECT() if hasattr(ctypes, "wintypes") else None
    import ctypes.wintypes as wt
    rc = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rc))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w <= 0 or h <= 0:
        raise RuntimeError("窗口尺寸异常 %dx%d" % (w, h))

    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    ok = user32.PrintWindow(hwnd, mdc, 2)          # 2 = PW_RENDERFULLCONTENT
    if not ok:
        gdi32.BitBlt(mdc, 0, 0, w, h, hdc, 0, 0, 0x00CC0020)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32)]

    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.biWidth = w
    bi.biHeight = -h
    bi.biPlanes = 1
    bi.biBitCount = 32
    bi.biCompression = 0
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, hdc)
    if region:
        x, y, rw, rh = region
        img = img.crop((x, y, x + rw, y + rh))

    # 兜底：PrintWindow 对 Electron/Chromium 常返回全黑 → 改抓屏幕
    if _is_black(img):
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.4)
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=(rc.left, rc.top, rc.right, rc.bottom), all_screens=True).convert("RGB")
        if region:
            x, y, rw, rh = region
            img = img.crop((x, y, x + rw, y + rh))
        print("  （PrintWindow 全黑，已改用屏幕抓取）")
    return img


def _is_black(img, thresh=3.0):
    try:
        import numpy as np
        a = np.asarray(img.convert("L"), dtype="float32")
        return float(a.mean()) < thresh
    except Exception:
        return False


# ---------- 模型服务 ----------
def health():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def gpu_free_mib():
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                            "--format=csv,noheader,nounits"],
                           capture_output=True, text=True).stdout.strip().split("\n")[0]
        used, total = [int(x) for x in o.split(",")]
        return total - used
    except Exception:
        return -1


def ensure_server(need_mib=7000):
    if health():
        return True
    free = gpu_free_mib()
    if 0 <= free < need_mib:
        print("  ❌ GPU 剩余显存不足（剩 %d MiB，需约 %d）——双轨流水线在跑就先停它" % (free, need_mib))
        return False
    logf = open(r"D:\\vision-work\日志\眼睛服务.err", "w", encoding="utf-8")
    subprocess.Popen([EXE, "-m", GLM, "--mmproj", MM, "-ngl", "99", "-c", "8192",
                      "-np", "1", "-fa", "on", "-t", "8", "-ub", "2048", "-b", "2048",
                      "--host", "127.0.0.1", "--port", str(PORT)],
                     stdout=subprocess.DEVNULL, stderr=logf)
    t0 = time.time()
    while time.time() - t0 < 600:
        if health():
            print("  眼睛服务已就绪（%.0f 秒）" % (time.time() - t0))
            return True
        time.sleep(3)
    print("  ❌ 眼睛服务起不来，看日志 D:\\大肥鱼专用\\日志\\眼睛服务.err")
    return False


def see(img, question, max_tokens=500, width=1280):
    im = img
    if im.width > width:
        im = im.resize((width, int(im.height * width / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode()
    # 眼睛专用提示词（system 注入）+ 300 token 上限，只对本插件生效
    msgs, mt = eye_proto.wrap(question, max_tokens)
    msgs[1]["content"] = [
        {"type": "text", "text": msgs[1]["content"]},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]
    body = {"model": "m", "messages": msgs, "max_tokens": mt, "temperature": 0.1}
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % PORT,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=1800) as r:
        d = json.loads(r.read().decode())
    dt = time.time() - t0
    u = d.get("usage") or {}
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    txt = (msg.get("content") or "").strip() or (msg.get("reasoning_content") or "").strip()
    parsed = eye_proto.parse(txt)
    # 事件日志直出：我读这个文件就能立刻反馈，不必再问一轮
    eye_proto.log({"question": question[:120], "sec": round(dt, 1),
                   "prompt_tokens": u.get("prompt_tokens", 0),
                   "state": parsed["state"], "events": parsed["events"], "raw": txt[:800]})
    return dt, u.get("prompt_tokens", 0), txt, parsed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window")
    ap.add_argument("--hwnd", type=int, help="直接给窗口句柄（比按标题找更可靠）")
    ap.add_argument("--image")
    ap.add_argument("--q", default="这张图里有什么？如果这是聊天窗口，请列出每条消息的发送者和内容。")
    ap.add_argument("--region", help="x,y,w,h")
    ap.add_argument("--shot-only", action="store_true")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--maxtok", type=int, default=300, help="眼睛默认 300 token 上限")
    a = ap.parse_args()

    os.makedirs(SHOT_DIR, exist_ok=True)

    if a.image:
        img = Image.open(a.image).convert("RGB")
        src = a.image
    elif a.hwnd:
        hwnd, title = a.hwnd, "(hwnd %d)" % a.hwnd
        region = None
        if a.region:
            region = [int(x) for x in a.region.split(",")]
        img = shot_window(hwnd, region)
        src = os.path.join(SHOT_DIR, "窗口_%s.png" % time.strftime("%H%M%S"))
        img.save(src)
        print("  抓到句柄 %d → %s ｜ %dx%d" % (hwnd, src, img.width, img.height))
    elif a.window:
        hits = find_window(a.window)
        if not hits:
            print("  找不到标题包含「%s」的窗口" % a.window); return
        hwnd, title = hits[0]
        region = None
        if a.region:
            region = [int(x) for x in a.region.split(",")]
        img = shot_window(hwnd, region)
        src = os.path.join(SHOT_DIR, "窗口_%s.png" % time.strftime("%H%M%S"))
        img.save(src)
        print("  抓到窗口：%s（%d 个匹配）→ %s ｜ %dx%d" % (title, len(hits), src, img.width, img.height))
    else:
        print("  需要 --window 或 --image"); return

    if a.shot_only:
        print("  只截图，不看"); return

    if not ensure_server():
        return
    dt, pt, txt, parsed = see(img, a.q, a.maxtok, a.width)
    print("\n  === 哈吉狐看到的（%.1f 秒 ｜ prompt %d）===\n" % (dt, pt))
    if parsed["state"]:
        print("   STATE:", parsed["state"])
    for ev in parsed["events"]:
        print("   EVENT:", ev)
    print("   原始输出:")
    for line in txt.split("\n"):
        if line.strip():
            print("     " + line)


if __name__ == "__main__":
    main()


