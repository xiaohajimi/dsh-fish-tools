# -*- coding: utf-8 -*-
"""眼睛插件 · 只对眼睛生效的提示词与输出协议（被 眼睛.py 导入）

设计要点（2026-11-29 大肥鱼定）：
  · 保持思考开（不关 enable_thinking）
  · max_tokens 上限 300（不短不长，够思考+给结论）
  · 只输出结构化事件行，不寒暄、不解释、不复述画面
  · 每次调用都写 眼睛事件.jsonl，我读文件就能直接反馈，不必再问一轮

输出协议（严格三行以内）：
  STATE|scene=...|changed=yes/no|conf=0.0-1.0
  EVENT|t=...|type=...|where=...|what=...|act=...|conf=...
  （可选）EVENT|... 最多 3 条
"""
import io
import json
import os
import re
import time

EVENT_LOG = r"D:\\vision-work\日志\眼睛事件.jsonl"

SYSTEM = """你是「眼睛」，不是解说员。你的输出会被程序解析，多余的词都是错误。

铁律：
1. 第一行必须是 STATE|scene=...|changed=yes/no|conf=0.00-1.00
2. 之后每行一个 EVENT|t=|type=|where=|what=|act=|conf=
3. 最多 3 条 EVENT；没有值得报的事件就只写 STATE 一行
4. 不复述整张图，不解释推理过程，不写"我看到""这张图显示"
5. type 只能是：popup（弹窗/提示）|menu（菜单/按钮）|text（新出现的文字）|state（状态变化，如血量/进度）|error（报错）|none
6. act 是"我该做什么"，只能是：wait（不用动）|click_text:目标|key:键|stop（停手）|ask（需要人判断）
7. 时间 t 用秒，不知道就写 t=?
8. 中文可以，但字段名、竖线、等号必须是英文半角

示例：
STATE|scene=game|changed=yes|conf=0.9
EVENT|t=12.4|type=popup|where=中央|what=弹出"是否退出"|act=click_text:取消|conf=0.85
"""


def wrap(question, max_tokens=300):
    """把用户问题包成眼睛请求（system + user）"""
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ], max_tokens


def parse(text):
    """把模型输出解析成 {state, events, raw}"""
    out = {"state": None, "events": [], "raw": text}
    for line in (text or "").split("\n"):
        s = line.strip()
        if s.startswith("STATE|"):
            out["state"] = dict(kv.split("=", 1) for kv in s[6:].split("|") if "=" in kv)
        elif s.startswith("EVENT|"):
            ev = dict(kv.split("=", 1) for kv in s[6:].split("|") if "=" in kv)
            if len(out["events"]) < 3:
                out["events"].append(ev)
    return out


def log(record):
    """每次调用写一行 JSONL（我看这个文件就能直接反馈）"""
    os.makedirs(os.path.dirname(EVENT_LOG), exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "epoch": time.time()}
    rec.update(record)
    with io.open(EVENT_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def recent(n=10):
    """读最近 n 条事件（给脑子用）"""
    if not os.path.isfile(EVENT_LOG):
        return []
    lines = io.open(EVENT_LOG, encoding="utf-8").read().strip().split("\n")
    return [json.loads(x) for x in lines[-n:] if x.strip()]
