# -*- coding: utf-8 -*-
"""双轨视觉工程 · 配置驱动运行器

用法（详见 教学\文档\双轨_使用说明.md）：
  python 双轨_运行.py --preset quick60                # 全流程
  python 双轨_运行.py --preset quick60 --stage t2     # 只跑某阶段（自动续跑）
  python 双轨_运行.py --preset quick60 --src X.mp4 --clip 120

参数来源：配置\双轨运行参数.json（预设）；命令行可覆盖。
断点：<out_root>\checkpoint.json（每帧/每窗完成后写）
"""
import argparse
import base64
import glob
import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from PIL import Image, ImageDraw

CFG = r"D:\\vision-work\配置\双轨运行参数.json"
VL = r"D:\\vision-work\脚本\视觉层.py"
P_GLM, P_Q30 = 8093, 8098


# ---------------- 基础 ----------------
def load_cfg(preset, overrides):
    d = json.load(io.open(CFG, encoding="utf-8"))
    if preset not in d["预设"]:
        raise SystemExit("预设不存在：%s（可选：%s）" % (preset, "、".join(d["预设"])))
    p = dict(d["预设"][preset])
    p.update(d["模型"])
    p.update({k: v for k, v in overrides.items() if v is not None})
    return p


def dirs(p):
    root = p["out_root"]
    ds = {k: os.path.join(root, v) for k, v in {
        "raw": "01_原图帧", "ann": "02_标注帧", "t1": "03_轨道1",
        "t2": "04_轨道2", "sum": "05_总结", "rep": "06_报告"}.items()}
    for d in ds.values():
        os.makedirs(d, exist_ok=True)
    ds["root"] = root
    return ds


def log(ds, msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print("  " + line, flush=True)
    with io.open(os.path.join(ds["rep"], "进度.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def ck_load(ds):
    p = os.path.join(ds["root"], "checkpoint.json")
    if os.path.isfile(p):
        try:
            return json.load(io.open(p, encoding="utf-8"))
        except Exception:
            pass
    return {"prep": False, "t1_done": [], "t2_done": []}


def ck_save(ds, ck):
    json.dump(ck, io.open(os.path.join(ds["root"], "checkpoint.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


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


def server(p, extra, tag):
    logf = open(os.path.join(r"D:\\vision-work\日志", "双轨_%s.err" % tag), "w", encoding="utf-8")
    args = [p["llama_server"], "-m", p["glm"], "--mmproj", p["glm_mmproj"],
            "-ngl", "99", "-fa", "on", "-t", "8", "-ub", "2048", "-b", "2048",
            "--host", "127.0.0.1", "--port", str(P_GLM)] + extra
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=logf), logf


def stop(proc, logf):
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
    logf.close()
    time.sleep(2)


def b64(path, width):
    im = Image.open(path).convert("RGB")
    if im.width > width:
        im = im.resize((width, int(im.height * width / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=86)
    return base64.b64encode(buf.getvalue()).decode()


def ask(port, content, max_tokens, timeout=3600):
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


# ---------------- 阶段 ----------------
def stage_prep(p, ds, ck):
    if ck.get("prep"):
        log(ds, "prep 已完成，跳过"); return
    log(ds, "prep：切 %ds @ %dfps ｜ 源 %s" % (p["clip_sec"], p["fps"], os.path.basename(p["src"])))
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-t", str(p["clip_sec"]), "-i", p["src"], "-vf", "fps=%d" % p["fps"],
                    "-q:v", "2", os.path.join(ds["raw"], "f%05d.jpg")], check=False)
    n = len(glob.glob(os.path.join(ds["raw"], "*.jpg")))
    step = max(1, int(p["fps"] / max(1, p["t1_fps"])))
    t1_idx = list(range(1, n + 1, step))
    span = int(p["win_sec"] * p["fps"])
    wins = []
    for s in range(0, max(1, p["clip_sec"] - p["win_sec"] + 1), max(1, int(p["win_stride"]))):
        base = s * p["fps"] + 1
        k = p["win_frames"]
        idx = [base + int(i * (span - 1) / max(1, k - 1)) for i in range(k)]
        idx = [i for i in idx if 1 <= i <= n]
        if len(idx) >= max(4, k - 2):
            wins.append({"win": s + 1, "idx": idx})
    log(ds, "prep：%d 帧 ｜ 轨道1 %d 帧 ｜ %d 个窗口" % (n, len(t1_idx), len(wins)))

    import importlib.util
    spec = importlib.util.spec_from_file_location("vl", VL)
    vl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vl)
    need = sorted(set(t1_idx) | {i for w in wins for i in w["idx"]})
    t0 = time.time()
    for k, i in enumerate(need, 1):
        dst = os.path.join(ds["ann"], "标注_%05d.png" % i)
        if os.path.isfile(dst):
            continue
        src = os.path.join(ds["raw"], "f%05d.jpg" % i)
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
        if k % 50 == 0:
            el = time.time() - t0
            log(ds, "  标注 %d/%d ｜ %.1f 分 ｜ 还需 %.0f 分" % (k, len(need), el / 60,
                                                          (len(need) - k) * el / k / 60))
    json.dump({"frames": n, "t1_idx": t1_idx, "wins": wins},
              io.open(os.path.join(ds["root"], "计划.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    ck["prep"] = True
    ck_save(ds, ck)


def stage_t1(p, ds, ck):
    plan = json.load(io.open(os.path.join(ds["root"], "计划.json"), encoding="utf-8"))
    todo = [i for i in plan["t1_idx"] if i not in ck["t1_done"]]
    if not todo:
        log(ds, "t1 已完成，跳过"); return
    log(ds, "t1：%d 帧，%d 槽并发，宽 %d" % (len(todo), p["t1_slots"], p["t1_width"]))
    proc, logf = server(p, ["-np", str(p["t1_slots"]), "-c", str(p["t1_ctx"])], "t1")
    if not wait(P_GLM):
        log(ds, "t1 服务没起来"); stop(proc, logf); return
    lock, it = threading.Lock(), iter(todo)
    try:
        def worker(wid):
            while True:
                with lock:
                    try:
                        i = next(it)
                    except StopIteration:
                        return
                try:
                    content = [{"type": "text", "text":
                                "这一帧是视频画面。请回答：① 画面里有什么（人物/物体/背景）"
                                "② 有无文字（照抄）③ 光线与色调 ④ 一句话概括"},
                               {"type": "text", "text": "原图："},
                               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(ds["raw"], "f%05d.jpg" % i), p["t1_width"])}},
                               {"type": "text", "text": "标注图："},
                               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(ds["ann"], "标注_%05d.png" % i), p["t1_width"])}}]
                    dt, pt, ct, txt = ask(P_GLM, content, p["t1_maxtok"])
                    io.open(os.path.join(ds["t1"], "帧%05d.md" % i), "w", encoding="utf-8").write(
                        "# 轨道1 · 第 %d 帧（%.1f 秒处）\n\n- %.1f 秒 ｜ prompt %d ｜ 输出 %d\n\n%s\n"
                        % (i, (i - 1) / p["fps"], dt, pt, ct, txt))
                    with lock:
                        ck["t1_done"].append(i)
                        if len(ck["t1_done"]) % 5 == 0:
                            ck_save(ds, ck)
                    log(ds, "  t1 帧%d（槽%d，%.1f 秒）累计 %d" % (i, wid, dt, len(ck["t1_done"])))
                except Exception as e:
                    log(ds, "  t1 帧%d 失败：%s" % (i, str(e)[:70]))
        ths = [threading.Thread(target=worker, args=(w,)) for w in range(p["t1_slots"])]
        for t in ths: t.start()
        for t in ths: t.join()
    finally:
        stop(proc, logf); ck_save(ds, ck)


def stage_t2(p, ds, ck):
    plan = json.load(io.open(os.path.join(ds["root"], "计划.json"), encoding="utf-8"))
    todo = [w for w in plan["wins"] if w["win"] not in ck["t2_done"]]
    if not todo:
        log(ds, "t2 已完成，跳过"); return
    log(ds, "t2：%d 窗口，%d 槽并发，窗 %ds 步长 %ds，宽 %d" % (
        len(todo), p["t2_slots"], p["win_sec"], p["win_stride"], p["t2_width"]))
    proc, logf = server(p, ["-np", str(p["t2_slots"]), "-c", str(p["t2_ctx"])], "t2")
    if not wait(P_GLM):
        log(ds, "t2 服务没起来"); stop(proc, logf); return
    lock, it = threading.Lock(), iter(todo)
    try:
        def worker(wid):
            while True:
                with lock:
                    try:
                        w = next(it)
                    except StopIteration:
                        return
                try:
                    content = [{"type": "text", "text":
                                "这是视频的一个 %d 秒片段（从第 %d 秒开始，%d 个时刻按时间顺序，"
                                "每刻给了原图和标注图）。请回答：① 发生了什么、动作如何衔接 "
                                "② 帧间有无跳变 ③ 出现的文字 ④ 3-5 个特征标签 ⑤ 标注框有无框错"
                                % (p["win_sec"], w["win"] - 1, len(w["idx"]))}]
                    for k, i in enumerate(w["idx"], 1):
                        content.append({"type": "text", "text": "第 %d 刻 原图：" % k})
                        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(ds["raw"], "f%05d.jpg" % i), p["t2_width"])}})
                        content.append({"type": "text", "text": "第 %d 刻 标注：" % k})
                        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(os.path.join(ds["ann"], "标注_%05d.png" % i), p["t2_width"])}})
                    dt, pt, ct, txt = ask(P_GLM, content, p["t2_maxtok"])
                    io.open(os.path.join(ds["t2"], "窗%04d_%d-%d秒.md" % (
                        w["win"], w["win"] - 1, w["win"] - 1 + p["win_sec"])),
                        "w", encoding="utf-8").write(
                        "# 轨道2 · 窗口 %d（%d~%d 秒）\n\n- %.1f 秒 ｜ prompt %d ｜ 输出 %d\n\n%s\n"
                        % (w["win"], w["win"] - 1, w["win"] - 1 + p["win_sec"], dt, pt, ct, txt))
                    with lock:
                        ck["t2_done"].append(w["win"])
                        ck_save(ds, ck)
                    log(ds, "  t2 窗%d（槽%d，%.1f 秒，prompt %d）累计 %d/%d" % (
                        w["win"], wid, dt, pt, len(ck["t2_done"]), len(plan["wins"])))
                except Exception as e:
                    log(ds, "  t2 窗%d 失败：%s" % (w["win"], str(e)[:80]))
        ths = [threading.Thread(target=worker, args=(w,)) for w in range(p["t2_slots"])]
        for t in ths: t.start()
        for t in ths: t.join()
    finally:
        stop(proc, logf); ck_save(ds, ck)


def stage_sum(p, ds, ck):
    out = os.path.join(ds["sum"], "总结.md")
    if os.path.isfile(out):
        log(ds, "总结已存在，跳过"); return
    t1 = sorted(glob.glob(os.path.join(ds["t1"], "*.md")))
    t2 = sorted(glob.glob(os.path.join(ds["t2"], "*.md")))
    log(ds, "sum：读 %d 份轨道1 + %d 份轨道2" % (len(t1), len(t2)))
    body = []
    for f in t2:
        body.append("【%s】\n%s" % (os.path.basename(f), io.open(f, encoding="utf-8").read()[:700]))
    for f in t1[:40]:
        body.append("【%s】\n%s" % (os.path.basename(f), io.open(f, encoding="utf-8").read()[:350]))
    logf = open(os.path.join(r"D:\\vision-work\日志", "双轨_sum.err"), "w", encoding="utf-8")
    proc = subprocess.Popen([p["llama_server"], "-m", p["q30"], "-ngl", "999", "--n-cpu-moe", "36",
                             "-c", str(p["sum_ctx"]), "-fa", "on", "-t", "8",
                             "--host", "127.0.0.1", "--port", str(P_Q30)],
                            stdout=subprocess.DEVNULL, stderr=logf)
    try:
        if not wait(P_Q30):
            log(ds, "sum 服务没起来"); return
        prompt = ("以下是同一段视频的完整分析：轨道2 为每 %d 秒一窗、步长 %d 秒（相邻重叠），"
                  "轨道1 为每 %.1f 秒一帧的细节。请写总结：\n① 时间线（分几阶段、各做什么）\n"
                  "② 关键事件（引用原文）\n③ 画面类型判断\n④ 数据质量（标注是否有错、两层是否矛盾）\n"
                  "⑤ 结论（理解到什么程度、差什么）\n\n%s"
                  % (p["win_sec"], p["win_stride"], 1.0 / max(0.1, p["t1_fps"]), "\n\n".join(body)))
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
            "# 双轨总结（30B）\n\n- %.1f 秒 ｜ prompt %d ｜ 输出 %d\n\n%s\n"
            % (dt, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), txt))
        log(ds, "sum 完成：%.1f 秒" % dt)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
        logf.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preset", default="quick60")
    ap.add_argument("--stage", default="all", choices=["all", "prep", "t1", "t2", "sum"])
    ap.add_argument("--src")
    ap.add_argument("--clip", type=int)
    ap.add_argument("--t1-fps", type=int)
    ap.add_argument("--t1-width", type=int)
    ap.add_argument("--t2-width", type=int)
    ap.add_argument("--win-frames", type=int)
    ap.add_argument("--t2-ctx", type=int)
    ap.add_argument("--out-root")
    a = ap.parse_args()

    p = load_cfg(a.preset, {
        "src": a.src, "clip_sec": a.clip, "t1_fps": a.t1_fps, "t1_width": a.t1_width,
        "t2_width": a.t2_width, "win_frames": a.win_frames, "t2_ctx": a.t2_ctx,
        "out_root": a.out_root})
    ds = dirs(p)
    ck = ck_load(ds)
    t0 = time.time()
    log(ds, "=== 预设 %s ｜ 阶段 %s ｜ 源 %s ===" % (a.preset, a.stage, os.path.basename(p["src"])))
    if a.stage in ("all", "prep"):
        stage_prep(p, ds, ck)
    if a.stage in ("all", "t1"):
        stage_t1(p, ds, ck)
    if a.stage in ("all", "t2"):
        stage_t2(p, ds, ck)
    if a.stage in ("all", "sum"):
        stage_sum(p, ds, ck)
    log(ds, "=== 阶段 %s 结束：%.1f 分钟 ===" % (a.stage, (time.time() - t0) / 60))


if __name__ == "__main__":
    main()
