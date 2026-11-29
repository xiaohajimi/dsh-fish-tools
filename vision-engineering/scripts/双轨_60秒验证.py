# -*- coding: utf-8 -*-
"""双轨验证：60 秒素材，轨道1（4 槽并发·2帧/秒）+ 轨道2（2 槽并发·滑窗1秒步长）

规格来自 配置\视觉工程_双轨规格.json（2026-11-29 定）：
  轨道1  全程 2 帧/秒，1280 宽，4 槽并发，原图+标注
  轨道2  窗口 3 秒、步长 1 秒（1-3、2-4、3-5…），每窗 10 帧，720p，2 槽并发，原图+标注
  每窗完成写 checkpoint；中间拼图随时删；报告/标注/总结不删

用法：python 双轨_60秒验证.py [--stage all|prep|t1|t2|sum]
"""
import argparse
import base64
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from PIL import Image, ImageDraw

ROOT = r"D:\\vision-work\流水线试跑\双轨60s"
D_RAW = os.path.join(ROOT, "01_原图帧")
D_ANN = os.path.join(ROOT, "02_标注帧")
D_T1 = os.path.join(ROOT, "03_轨道1")
D_T2 = os.path.join(ROOT, "04_轨道2")
D_SUM = os.path.join(ROOT, "05_总结")
D_REP = os.path.join(ROOT, "06_报告")
CKPT = os.path.join(ROOT, "checkpoint.json")
STATUS = os.path.join(D_REP, "进度.log")
SRC = r"D:\\vision-work\素材\动画_5min.mp4"
CLIP_SEC = 60
FPS = 12

EXE = r"D:\llama-build\build-120a\bin\Release\llama-server.exe"
GLM = r"D:\\vision-work\models\哈吉狐量化\glm-4.6v-flash-mxfp4.gguf"
MM = r"C:\\Users\\YOURNAME\models\glm-4.6v-flash\mmproj-F16.gguf"
Q30 = (r"C:\\Users\\YOURNAME\.lmstudio\models\mradermacher\Qwen3-30B-i1-IQ4_XS"
       + "\\Qwen3-30B-A3B-Thinking-2507-Claude-4.5-Sonnet-High-Reasoning-Distill.i1-IQ4_XS.gguf")
P_GLM, P_Q30 = 8093, 8098
VL = r"D:\\vision-work\脚本\视觉层.py"

for d in (D_RAW, D_ANN, D_T1, D_T2, D_SUM, D_REP):
    os.makedirs(d, exist_ok=True)


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print("  " + line, flush=True)
    with io.open(STATUS, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def ckpt_load():
    if os.path.isfile(CKPT):
        try:
            return json.load(io.open(CKPT, encoding="utf-8"))
        except Exception:
            pass
    return {"prep": False, "t1_done": [], "t2_done": []}


def ckpt_save(c):
    json.dump(c, io.open(CKPT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def wait(port, timeout=900):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(3)
    return False


def start_server(port, extra, name):
    logf = open(os.path.join(r"D:\\vision-work\日志", name), "w", encoding="utf-8")
    args = [EXE, "-m", GLM, "--mmproj", MM, "-ngl", "99", "-fa", "on", "-t", "8",
            "--host", "127.0.0.1", "--port", str(port)] + extra
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=logf)
    return p, logf


def stop(p, logf):
    p.terminate()
    try:
        p.wait(timeout=20)
    except Exception:
        p.kill()
    logf.close()
    time.sleep(2)


def b64(path, width):
    im = Image.open(path).convert("RGB")
    if im.width > width:
        im = im.resize((width, int(im.height * width / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=86)
    return base64.b64encode(buf.getvalue()).decode()


def ask(port, content, max_tokens=400, timeout=3600):
    body = {"model": "m", "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens, "temperature": 0.1}
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % port,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    dt = time.time() - t0
    u = d.get("usage") or {}
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    txt = (msg.get("content") or "").strip() or (msg.get("reasoning_content") or "").strip()
    return dt, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), txt


# ---------- 阶段 prep：切帧 + 选帧 + 标注 ----------
def stage_prep(ck):
    if ck.get("prep"):
        log("prep 已完成，跳过")
        return
    log("prep：切 %d 秒，%d fps" % (CLIP_SEC, FPS))
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-t", str(CLIP_SEC), "-i", SRC, "-vf", "fps=%d" % FPS,
                    "-q:v", "2", os.path.join(D_RAW, "f%05d.jpg")], check=False)
    n = len(glob.glob(os.path.join(D_RAW, "*.jpg")))
    log("prep：切出 %d 帧" % n)

    # 轨道1 用：每 6 帧取 1（12fps → 2fps）
    t1_idx = list(range(1, n + 1, 6))
    # 轨道2 用：每个窗口 3 秒 = 36 帧，取 10 帧均匀；窗口起点按 1 秒步长
    wins = []
    for start_sec in range(0, max(1, CLIP_SEC - 2)):
        s = start_sec * FPS + 1
        idx = [s + int(k * 35 / 9) for k in range(10)]
        idx = [i for i in idx if i <= n]
        if len(idx) >= 8:
            wins.append({"win": start_sec + 1, "idx": idx})

    import importlib.util
    spec = importlib.util.spec_from_file_location("vl", VL)
    vl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vl)

    need = sorted(set(t1_idx) | {i for w in wins for i in w["idx"]})
    log("prep：需要标注 %d 帧（轨道1 %d + 轨道2 采样）" % (len(need), len(t1_idx)))
    t0 = time.time()
    for k, i in enumerate(need, 1):
        src = os.path.join(D_RAW, "f%05d.jpg" % i)
        dst = os.path.join(D_ANN, "标注_%05d.png" % i)
        if os.path.isfile(dst):
            continue
        im = Image.open(src).convert("RGB")
        d = ImageDraw.Draw(im)
        try:
            r = vl.run(src, None, 1.0)
            for it in r["items"][:80]:
                x, y, w, h = it["box"]
                d.rectangle([x, y, x + w, y + h], outline=(204, 231, 88), width=2)
        except Exception:
            pass
        im.save(dst)
        if k % 25 == 0:
            el = time.time() - t0
            log("  标注 %d/%d ｜ %.1f 分钟 ｜ 预计还需 %.0f 分钟" % (
                k, len(need), el / 60, (len(need) - k) * el / k / 60))

    json.dump({"frames": n, "t1_idx": t1_idx, "wins": wins},
              io.open(os.path.join(ROOT, "计划.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    ck["prep"] = True
    ckpt_save(ck)
    log("prep 完成：%d 帧 ｜ 轨道1 %d 帧 ｜ %d 个窗口" % (n, len(t1_idx), len(wins)))


# ---------- 阶段 t1：4 槽并发，每帧一个请求 ----------
def stage_t1(ck):
    plan = json.load(io.open(os.path.join(ROOT, "计划.json"), encoding="utf-8"))
    todo = [i for i in plan["t1_idx"] if i not in ck["t1_done"]]
    if not todo:
        log("t1 已完成，跳过")
        return
    log("t1：%d 帧，4 槽并发" % len(todo))
    p, logf = start_server(P_GLM, ["-np", "4", "-c", "16384", "-ub", "2048", "-b", "2048"], "60s_t1.err")
    if not wait(P_GLM):
        log("t1 服务没起来"); stop(p, logf); return
    try:
        lock = threading.Lock()
        idx_iter = iter(todo)

        def worker(wid):
            while True:
                with lock:
                    try:
                        i = next(idx_iter)
                    except StopIteration:
                        return
                try:
                    content = [{"type": "text", "text":
                                "这一帧是动画画面。请回答：① 画面里有什么（人物/物体/背景）"
                                "② 有无文字（照抄）③ 光线与色调 ④ 一句话概括这一帧"},
                               {"type": "text", "text": "原图："},
                               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(D_RAW, "f%05d.jpg" % i), 1280)}},
                               {"type": "text", "text": "标注图："},
                               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(D_ANN, "标注_%05d.png" % i), 1280)}}]
                    dt, pt, ct, txt = ask(P_GLM, content, 350)
                    io.open(os.path.join(D_T1, "帧%05d.md" % i), "w", encoding="utf-8").write(
                        "# 轨道1 · 第 %d 帧（%.0f 秒处）\n\n- %.1f 秒 ｜ prompt %d ｜ 输出 %d\n\n%s\n" % (
                            i, (i - 1) / FPS, dt, pt, ct, txt))
                    with lock:
                        ck["t1_done"].append(i)
                        if len(ck["t1_done"]) % 5 == 0:
                            ckpt_save(ck)
                    log("  t1 帧%d 完成（槽%d，%.1f 秒）｜ 累计 %d" % (i, wid, dt, len(ck["t1_done"])))
                except Exception as e:
                    log("  t1 帧%d 失败：%s" % (i, str(e)[:60]))

        ths = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
    finally:
        stop(p, logf)
        ckpt_save(ck)
    log("t1 结束：已完成 %d 帧" % len(ck["t1_done"]))


# ---------- 阶段 t2：2 槽并发，滑窗 ----------
def stage_t2(ck):
    plan = json.load(io.open(os.path.join(ROOT, "计划.json"), encoding="utf-8"))
    todo = [w for w in plan["wins"] if w["win"] not in ck["t2_done"]]
    if not todo:
        log("t2 已完成，跳过")
        return
    log("t2：%d 个窗口，2 槽并发（每槽 24K）" % len(todo))
    p, logf = start_server(P_GLM, ["-np", "2", "-c", "49152", "-ub", "2048", "-b", "2048"], "60s_t2.err")
    if not wait(P_GLM):
        log("t2 服务没起来"); stop(p, logf); return
    try:
        lock = threading.Lock()
        it = iter(todo)

        def worker(wid):
            while True:
                with lock:
                    try:
                        w = next(it)
                    except StopIteration:
                        return
                win = w["win"]
                try:
                    content = [{"type": "text", "text":
                                "这是动画片的一个 3 秒片段（从第 %d 秒开始，10 个时刻按时间顺序，"
                                "每个时刻给了原图和标注图）。请回答：① 这 3 秒发生了什么、动作怎么连 "
                                "② 帧与帧之间有没有跳变或断点 ③ 画面里出现过的文字 "
                                "④ 3-5 个特征标签 ⑤ 标注框有没有框错的东西" % (win - 1)}]
                    for k, i in enumerate(w["idx"], 1):
                        content.append({"type": "text", "text": "第 %d 刻 原图：" % k})
                        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(D_RAW, "f%05d.jpg" % i), 1280)}})
                        content.append({"type": "text", "text": "第 %d 刻 标注：" % k})
                        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(D_ANN, "标注_%05d.png" % i), 1280)}})
                    dt, pt, ct, txt = ask(P_GLM, content, 600)
                    io.open(os.path.join(D_T2, "窗%02d_%d-%d秒.md" % (win, win - 1, win + 2)),
                            "w", encoding="utf-8").write(
                        "# 轨道2 · 窗口 %d（%d-%d 秒）\n\n- %.1f 秒 ｜ prompt %d ｜ 输出 %d\n\n%s\n" % (
                            win, win - 1, win + 2, dt, pt, ct, txt))
                    with lock:
                        ck["t2_done"].append(win)
                        ckpt_save(ck)
                    log("  t2 窗%d 完成（槽%d，%.1f 秒）｜ 累计 %d/%d" % (
                        win, wid, dt, len(ck["t2_done"]), len(plan["wins"])))
                except Exception as e:
                    log("  t2 窗%d 失败：%s" % (win, str(e)[:70]))

        ths = [threading.Thread(target=worker, args=(w,)) for w in range(2)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
    finally:
        stop(p, logf)
        ckpt_save(ck)
    log("t2 结束：已完成 %d/%d 窗口" % (len(ck["t2_done"]), len(plan["wins"])))


# ---------- 阶段 sum：30B 汇总 ----------
def stage_sum(ck):
    out = os.path.join(D_SUM, "总结.md")
    if os.path.isfile(out):
        log("总结已存在，跳过"); return
    t1 = sorted(glob.glob(os.path.join(D_T1, "*.md")))
    t2 = sorted(glob.glob(os.path.join(D_T2, "*.md")))
    log("sum：读 %d 份轨道1 + %d 份轨道2" % (len(t1), len(t2)))
    body = []
    for p in t2[:40]:
        body.append("【%s】\n%s" % (os.path.basename(p), io.open(p, encoding="utf-8").read()[:700]))
    for p in t1[:30]:
        body.append("【%s】\n%s" % (os.path.basename(p), io.open(p, encoding="utf-8").read()[:400]))

    logf = open(r"D:\\vision-work\日志\60s_sum.err", "w", encoding="utf-8")
    p = subprocess.Popen([EXE, "-m", Q30, "-ngl", "999", "--n-cpu-moe", "36",
                          "-c", "32768", "-fa", "on", "-t", "8",
                          "--host", "127.0.0.1", "--port", str(P_Q30)],
                         stdout=subprocess.DEVNULL, stderr=logf)
    try:
        if not wait(P_Q30):
            log("sum 服务没起来"); return
        prompt = ("以下是同一段 60 秒动画的完整分析：轨道2 是每 3 秒一个窗口、步长 1 秒（相邻窗口重叠 1 秒），"
                  "轨道1 是每 0.5 秒一帧的细节。请写总结：\n① 时间线：这 60 秒分成几个阶段，各在做什么\n"
                  "② 关键事件（引用原文）\n③ 画面类型判断（动画/实拍、有无字幕）\n"
                  "④ 数据质量：标注框有没有错、轨道1 与轨道2 有无矛盾\n"
                  "⑤ 结论：自动理解到什么程度、还差什么\n\n" + "\n\n".join(body))
        body_req = {"model": "m", "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 2000, "temperature": 0.2}
        req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % P_Q30,
                                     data=json.dumps(body_req).encode(),
                                     headers={"Content-Type": "application/json"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=7200) as r:
            d = json.loads(r.read().decode())
        dt = time.time() - t0
        u = d.get("usage") or {}
        msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
        txt = (msg.get("content") or "").strip() or (msg.get("reasoning_content") or "").strip()
        io.open(out, "w", encoding="utf-8").write(
            "# 60 秒动画 · 双轨总结（30B）\n\n- %.1f 秒 ｜ prompt %d ｜ 输出 %d\n\n%s\n" % (
                dt, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), txt))
        log("sum 完成：%.1f 秒" % dt)
    finally:
        p.terminate()
        try:
            p.wait(timeout=15)
        except Exception:
            p.kill()
        logf.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all")
    a = ap.parse_args()
    ck = ckpt_load()
    t0 = time.time()
    if a.stage in ("all", "prep"):
        stage_prep(ck)
    if a.stage in ("all", "t1"):
        stage_t1(ck)
    if a.stage in ("all", "t2"):
        stage_t2(ck)
    if a.stage in ("all", "sum"):
        stage_sum(ck)
    log("=== 阶段 %s 结束，总耗时 %.1f 分钟 ===" % (a.stage, (time.time() - t0) / 60))


if __name__ == "__main__":
    main()
