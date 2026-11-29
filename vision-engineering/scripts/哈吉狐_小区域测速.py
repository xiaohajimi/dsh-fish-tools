# -*- coding: utf-8 -*-
"""哈吉狐读小区域测速：只截最新一条消息，关思考，测延迟与准确度"""
import base64
import io
import json
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from PIL import Image

PORT = 8101


def ask(img, prompt, thinking=False, max_tokens=120):
    im = img.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode()
    body = {
        "model": "m",
        "messages": [
            {"role": "system", "content": "你是眼睛。只输出要求的内容，不解释。"},
            {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]}],
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    if not thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % PORT,
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read().decode())
    dt = time.time() - t0
    u = d.get("usage") or {}
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    return dt, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), (msg.get("content") or "").strip()


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else r"D:\\vision-work\_临时\chat_zone_now.png"
    im = Image.open(path)
    print("   原图 %dx%d" % im.size, flush=True)

    # 只截下半部分（最新消息通常在底部）
    w, h = im.size
    small = im.crop((0, int(h * 0.55), w, h))
    print("   小区域 %dx%d" % small.size, flush=True)

    prompt = "这是 QQ 聊天的最后几条消息。只输出你能看见的最新一条消息的原文，不要解释。"

    for tag, img in (("小区域", small), ("整区", im)):
        try:
            dt, p, g, ans = ask(img, prompt)
            print("   [%s %dx%d] %.2f 秒 ｜ prompt %d ｜ 输出 %d" % (
                tag, img.size[0], img.size[1], dt, p, g), flush=True)
            print("      " + ans.replace("\n", " | ")[:150], flush=True)
        except Exception as e:
            print("   [%s] 失败: %s" % (tag, str(e)[:100]), flush=True)


if __name__ == "__main__":
    main()
