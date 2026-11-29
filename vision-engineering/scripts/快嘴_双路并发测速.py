# -*- coding: utf-8 -*-
"""Florence 双路并发测速：目标是 4 区处理压到 500ms 内

对比三组：
  A. 单实例 4 区（基线，实测 0.84s）
  B. 单实例 2 区
  C. 双实例并发（每路 2 区）
"""
import os
import sys
import threading
import time

os.environ.setdefault("HF_MODULES_CACHE", r"D:\\vision-work\_临时\hf_modules")
os.environ.setdefault("HF_HOME", r"D:\\vision-work\_临时\hf_home")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import torch
from PIL import Image
from transformers import AutoProcessor, AutoModelForCausalLM

MODEL = r"D:\\vision-work\models\Florence-2-large"
IMG = r"D:\\vision-work\_临时\chat_zone_now.png"
TASK = "<MORE_DETAILED_CAPTION>"


class Mouth:
    def __init__(self, name="m"):
        self.name = name
        self.proc = AutoProcessor.from_pretrained(MODEL, trust_remote_code=True)
        self.model = AutoModelForCausalLM.from_pretrained(
            MODEL, trust_remote_code=True, torch_dtype=torch.float16).to("cuda").eval()

    def describe(self, imgs, max_new=40):
        torch.cuda.synchronize()
        t0 = time.time()
        inputs = self.proc(text=[TASK] * len(imgs), images=imgs,
                          return_tensors="pt").to("cuda", torch.float16)
        with torch.no_grad():
            ids = self.model.generate(input_ids=inputs["input_ids"],
                                      pixel_values=inputs["pixel_values"],
                                      max_new_tokens=max_new, num_beams=1, do_sample=False)
        torch.cuda.synchronize()
        outs = []
        for t in self.proc.batch_decode(ids, skip_special_tokens=False):
            try:
                p = self.proc.post_process_generation(t, task=TASK, image_size=(imgs[0].width, imgs[0].height))
                outs.append((p.get(TASK) or "").strip())
            except Exception:
                outs.append(t.strip()[:80])
        return outs, (time.time() - t0) * 1000


def quad(img):
    w, h = img.size
    return [img.crop((0, 0, w // 2, h // 2)), img.crop((w // 2, 0, w, h // 2)),
            img.crop((0, h // 2, w // 2, h)), img.crop((w // 2, h // 2, w, h))]


def main():
    base = Image.open(IMG).convert("RGB")
    print("   图 %dx%d" % base.size, flush=True)

    t0 = time.time()
    m1 = Mouth("A")
    print("   实例1 加载 %.1f 秒 ｜ 显存 %.0f MB" % (
        time.time() - t0, torch.cuda.memory_allocated() / 1024 / 1024), flush=True)

    zs = quad(base)
    # 预热
    m1.describe(zs, max_new=16)

    # A: 单实例 4 区
    for i in range(2):
        outs, ms = m1.describe(zs)
        print("   A 单实例4区 [%d]: %.0f ms" % (i + 1, ms), flush=True)

    # B: 单实例 2 区
    for i in range(2):
        outs, ms = m1.describe(zs[:2])
        print("   B 单实例2区 [%d]: %.0f ms" % (i + 1, ms), flush=True)

    # C: 双实例并发
    t0 = time.time()
    m2 = Mouth("B")
    print("   实例2 加载 %.1f 秒 ｜ 显存合计 %.0f MB" % (
        time.time() - t0, torch.cuda.memory_allocated() / 1024 / 1024), flush=True)
    m2.describe(zs[2:], max_new=16)

    for i in range(3):
        res = {}
        def work(m, z, key):
            o, ms = m.describe(z)
            res[key] = ms
        th1 = threading.Thread(target=work, args=(m1, zs[:2], "a"))
        th2 = threading.Thread(target=work, args=(m2, zs[2:], "b"))
        t0 = time.time()
        th1.start(); th2.start()
        th1.join(); th2.join()
        wall = (time.time() - t0) * 1000
        print("   C 双路并发 [%d]: 墙钟 %.0f ms（路A %.0f ｜ 路B %.0f）" % (
            i + 1, wall, res.get("a", 0), res.get("b", 0)), flush=True)


if __name__ == "__main__":
    main()
