# -*- coding: utf-8 -*-
"""Florence-2-large 快嘴测速：单图 / 4 区批量"""
import os
import sys
import time

os.environ.setdefault("HF_MODULES_CACHE", r"D:\\vision-work\_临时\hf_modules")
os.environ.setdefault("HF_HOME", r"D:\\vision-work\_临时\hf_home")
os.makedirs(os.environ["HF_MODULES_CACHE"], exist_ok=True)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import torch
from PIL import Image
from transformers import AutoProcessor, AutoModelForCausalLM

MODEL_DIR = r"D:\\vision-work\models\Florence-2-large"
IMG = r"D:\\vision-work\_临时\zone_chat.png"
TASK = "<MORE_DETAILED_CAPTION>"


def load():
    t0 = time.time()
    proc = AutoProcessor.from_pretrained(MODEL_DIR, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_DIR, trust_remote_code=True, torch_dtype=torch.float16).to("cuda").eval()
    return proc, model, time.time() - t0


def run(proc, model, images, task=TASK, max_new=64):
    t0 = time.time()
    inputs = proc(text=[task] * len(images), images=images, return_tensors="pt").to("cuda", torch.float16)
    t_prep = time.time() - t0
    t1 = time.time()
    with torch.no_grad():
        ids = model.generate(input_ids=inputs["input_ids"], pixel_values=inputs["pixel_values"],
                             max_new_tokens=max_new, num_beams=1, do_sample=False)
    t_gen = time.time() - t1
    txts = proc.batch_decode(ids, skip_special_tokens=False)
    outs = []
    for t in txts:
        try:
            parsed = proc.post_process_generation(t, task=task, image_size=(images[0].width, images[0].height))
            outs.append((parsed.get(task) or "").strip())
        except Exception as e:
            outs.append("(解析失败) " + t[:80])
    return outs, t_prep, t_gen, time.time() - t0


def main():
    proc, model, t_load = load()
    print("   模型加载 %.1f 秒 ｜ 显存 %.0f MB" % (
        t_load, torch.cuda.memory_allocated() / 1024 / 1024), flush=True)

    base = Image.open(IMG).convert("RGB")
    print("   测试图 %dx%d" % (base.size), flush=True)

    # 预热
    run(proc, model, [base], max_new=16)
    print("   预热完成", flush=True)

    # 单图
    outs, tp, tg, tt = run(proc, model, [base], max_new=64)
    print("   [单图] 总 %.2f 秒（打包 %.2f + 生成 %.2f）" % (tt, tp, tg), flush=True)
    print("     输出: " + outs[0][:160], flush=True)

    # 4 区（同一张图切成 4 块）
    w, h = base.size
    zones = [base.crop((0, 0, w // 2, h // 2)), base.crop((w // 2, 0, w, h // 2)),
             base.crop((0, h // 2, w // 2, h)), base.crop((w // 2, h // 2, w, h))]
    outs4, tp4, tg4, tt4 = run(proc, model, zones, max_new=48)
    print("   [4 区] 总 %.2f 秒（打包 %.2f + 生成 %.2f）→ 每块 %.2f 秒" % (
        tt4, tp4, tg4, tt4 / 4), flush=True)
    for i, o in enumerate(outs4, 1):
        print("     区%d: %s" % (i, o[:100]), flush=True)


if __name__ == "__main__":
    main()
