# -*- coding: utf-8 -*-
"""LM Studio E2B 延迟实测：关思考 vs 200 token 思考预算

测三组：
  A. 精确小图（130x55，单条消息）关思考，短输出  → 目标 <300ms
  B. 三条消息（150x255）关思考
  C. 小图 + 开思考，max_tokens 200（思考预算）
"""
import base64
import io
import json
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from PIL import Image

PORT = 8102
MODEL = "m"
IMGS = {
    "单条消息 130x55": r"D:\\vision-work\_临时\最新文字消息.png",
    "三条消息 150x255": r"D:\\vision-work\_临时\他的三条消息.png",
}
PROMPT = "读出图里的文字。只输出文字本身，不要解释。"


def ask(img, thinking=False, max_tokens=40, prompt=PROMPT):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}]}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }
    if not thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % PORT,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read().decode())
    dt = time.time() - t0
    u = d.get("usage") or {}
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    return dt, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), (msg.get("content") or "").strip()


def bench(tag, path, thinking, max_tokens, n=3):
    img = Image.open(path)
    print("   [%s] 图 %dx%d ｜ 思考%s ｜ max_tokens %d" % (
        tag, img.width, img.height, "开" if thinking else "关", max_tokens), flush=True)
    # 预热一次（不计入）
    try:
        ask(img, thinking, max_tokens)
    except Exception as e:
        print("     预热失败: %s" % str(e)[:100], flush=True)
        return
    for i in range(n):
        try:
            dt, p, g, txt = ask(img, thinking, max_tokens)
            print("     第%d次: %6.0f ms ｜ prompt %d ｜ 输出 %d ｜ %s" % (
                i + 1, dt * 1000, p, g, txt.replace("\n", " ")[:60]), flush=True)
        except Exception as e:
            print("     第%d次失败: %s" % (i + 1, str(e)[:100]), flush=True)


def main():
    print("   === LM Studio E2B 延迟实测 ===", flush=True)
    for tag, path in IMGS.items():
        bench(tag, path, thinking=False, max_tokens=40)
    # 思考预算 200
    bench("单条消息 + 思考200", IMGS["单条消息 130x55"], thinking=True, max_tokens=200, n=2)


if __name__ == "__main__":
    main()
