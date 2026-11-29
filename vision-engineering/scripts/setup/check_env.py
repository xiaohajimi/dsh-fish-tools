#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""依赖自动补齐：检查缺什么 → 给出/执行安装命令 → 检查模型文件

用法：
  python scripts/setup/check_env.py            # 只检查，打印缺什么
  python scripts/setup/check_env.py --install  # 缺的自动装（pip 部分）
  python scripts/setup/check_env.py --models   # 只看模型文件在不在
"""
import argparse
import importlib.util
import os
import shutil
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 包名 → pip 名
PY_DEPS = {
    "torch": "torch",
    "torchvision": "torchvision",
    "transformers": "transformers==4.46.3",
    "timm": "timm",
    "PIL": "Pillow",
    "numpy": "numpy",
    "paramiko": "paramiko",
    "sentencepiece": "sentencepiece",
    "einops": "einops",
}

# 模型（相对 models/ 或绝对路径）
MODEL_FILES = [
    ("Florence-2-large", "models/Florence-2-large", 1500),
    ("GLM-4.6V-Flash MXFP4", "models/glm-4.6v-flash-mxfp4.gguf", 4800),
    ("GLM mmproj", "models/mmproj-F16.gguf", 1600),
]

MIRROR = "https://hf-mirror.com"


def has_module(name):
    return importlib.util.find_spec(name) is not None


def which(cmd):
    return shutil.which(cmd)


def check_python():
    print("   [Python 包]", flush=True)
    missing = []
    for mod, pipname in PY_DEPS.items():
        ok = has_module(mod)
        print("     %-14s %s" % (mod, "✓" if ok else "✗ 缺（pip install %s）" % pipname), flush=True)
        if not ok:
            missing.append(pipname)
    return missing


def check_torch_cuda():
    print("   [PyTorch CUDA]", flush=True)
    try:
        import torch
        ok = torch.cuda.is_available()
        print("     torch %s ｜ CUDA %s" % (torch.__version__, "✓" if ok else "✗ 不可用"), flush=True)
        if not ok:
            print("     → CPU 版 torch 装上了。卸载后装 CUDA 版：", flush=True)
            print("       pip uninstall -y torch torchvision", flush=True)
            print("       pip install torch==2.7.0 torchvision==0.22.0 "
                  "--index-url https://download.pytorch.org/whl/cu128", flush=True)
        return ok
    except Exception:
        print("     torch 未安装", flush=True)
        return False


def check_tools():
    print("   [外部工具]", flush=True)
    tools = {
        "nvidia-smi": "NVIDIA 驱动（必装）",
        "scrot": "Linux 截图（虚拟机内）",
        "xdotool": "Linux 键鼠注入（虚拟机内）",
        "ssh": "连虚拟机",
    }
    for t, why in tools.items():
        ok = which(t) is not None
        # scrot/xdotool 在宿主机上通常没有，属于正常
        note = "✓" if ok else "✗（%s）" % why
        if t in ("scrot", "xdotool"):
            note += "  [虚拟机内需要，宿主机没有是正常的]"
        print("     %-12s %s" % (t, note), flush=True)


def check_models():
    print("   [模型文件]", flush=True)
    ok_all = True
    for name, rel, need_mb in MODEL_FILES:
        p = rel if os.path.isabs(rel) else os.path.join(ROOT, rel)
        if os.path.exists(p):
            if os.path.isdir(p):
                size_mb = sum(os.path.getsize(os.path.join(dp, f))
                              for dp, _, fs in os.walk(p) for f in fs) / 1024 ** 2
            else:
                size_mb = os.path.getsize(p) / 1024 ** 2
            flag = "✓" if size_mb >= need_mb * 0.8 else "△ 偏小"
            print("     %-24s %s ｜ %.0f MB" % (name, flag, size_mb), flush=True)
        else:
            ok_all = False
            print("     %-24s ✗ 缺（预期 %.0f MB）" % (name, need_mb), flush=True)
    if not ok_all:
        print("\n     下载命令（国内镜像）：", flush=True)
        print("       # Florence-2-large", flush=True)
        print("       huggingface-cli download microsoft/Florence-2-large "
              "--local-dir models/Florence-2-large --repo-type model", flush=True)
        print("       # GLM（用 hf-mirror）", flush=True)
        print("       export HF_ENDPOINT=%s" % MIRROR, flush=True)
    return ok_all


def install_pip(missing):
    if not missing:
        return
    print("\n   开始安装缺失的包：", flush=True)
    ok_list, fail_list = [], []
    for pkg in missing:
        cmd = [sys.executable, "-m", "pip", "install", pkg,
               "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]
        print("     $ " + " ".join(cmd), flush=True)
        p = subprocess.run(cmd, capture_output=True, text=True)
        (ok_list if p.returncode == 0 else fail_list).append(pkg)
    print("     成功: %s" % (", ".join(ok_list) or "-"), flush=True)
    if fail_list:
        print("     失败: %s（手动装试试）" % ", ".join(fail_list), flush=True)
        print("     ⚠ torch 建议按 CUDA 版本单独装，见上面提示", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--models", action="store_true")
    a = ap.parse_args()

    print("=== 视觉工程 环境自检 ===\n", flush=True)
    if a.models:
        check_models()
        return

    missing = check_python()
    check_torch_cuda()
    check_tools()
    check_models()

    if a.install:
        # torch 不自动装（避免装成 CPU 版）
        missing = [m for m in missing if not m.startswith("torch")]
        install_pip(missing)
    elif missing:
        print("\n   缺 %d 个包。加 --install 自动装（torch 除外，按提示手动装）" % len(missing), flush=True)

    print("\n   下一步：", flush=True)
    print("     python scripts/setup/auto_config.py --write   # 按硬件写配置", flush=True)


if __name__ == "__main__":
    main()
