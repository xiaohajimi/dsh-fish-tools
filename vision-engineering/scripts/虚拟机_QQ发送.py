# -*- coding: utf-8 -*-
"""虚拟机 QQ 发送：点输入框 → 注入文字 → 回车

ASCII 走 VBoxManage keyboardputstring（真键盘事件，QQ 接受）
中文走剪贴板 + Ctrl+V（VBox 底层注入组合键）

用法：
  python 虚拟机_QQ发送.py "hello"
  python 虚拟机_QQ发送.py "中文也可以" --enter
"""
import argparse
import base64
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import paramiko
import subprocess

VBM = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
VM = "DSH_Screen"
ENV = "export DISPLAY=:0; export XAUTHORITY=/run/user/1000/gdm/Xauthority; "
INPUT_XY = (900, 795)      # 兜底值（1920x1080 实测）；实际按窗口几何动态算
ENTER = ["1c", "9c"]        # Enter down/up
CTRL_V = ["1d", "2e", "ae", "9d"]   # Ctrl down, V down, V up, Ctrl up


def vm():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect("127.0.0.1", 2222, "dsh", "CHANGE_ME_VM_PASSWORD", timeout=25)
    return c


def run(c, cmd, t=120):
    i, o, e = c.exec_command(cmd, timeout=t)
    return (o.read().decode("utf-8", "replace") + e.read().decode("utf-8", "replace")).strip()


def vbox(*args):
    return subprocess.run([VBM, "controlvm", VM] + list(args),
                          capture_output=True, text=True)


def is_ascii(s):
    try:
        s.encode("ascii")
        return True
    except Exception:
        return False


def send(text, enter=True, focus=True):
    c = vm()
    try:
        if focus:
            # 激活 QQ 主窗口：按"面积最大"选（几何尺寸每次都变，不能写死）
            ids = run(c, ENV + "xdotool search --class qq", t=30).split()
            target, best = "", -1
            for w in ids:
                geo = run(c, ENV + "xdotool getwindowgeometry %s" % w, t=20)
                import re as _re
                m = _re.search(r"Geometry: (\d+)x(\d+)", geo)
                if m:
                    area = int(m.group(1)) * int(m.group(2))
                    if area > best:
                        best, target = area, w
            target = target or (ids[-1] if ids else "")
            if target:
                run(c, ENV + "xdotool windowactivate %s; sleep 0.6" % target, t=60)
            # 点输入框：按窗口几何动态算（窗口尺寸/位置每次启动都会变）
            import re as _re
            geo = run(c, ENV + "xdotool getwindowgeometry %s" % target, t=20)
            scr = run(c, ENV + "xdotool getdisplaygeometry", t=20).split()
            sw, sh = (int(scr[0]), int(scr[1])) if len(scr) >= 2 else (1920, 1080)
            m = _re.search(r"Position: (\d+),(\d+).*?Geometry: (\d+)x(\d+)", geo, _re.S)
            if m:
                wx, wy, ww, wh = (int(m.group(i)) for i in range(1, 5))
                # 输入文字行：窗口底部往上约 126px，水平约 44%
                ix = int(wx + ww * 0.50)
                iy = int(wy + wh - 165)
            else:
                ix, iy = INPUT_XY
            # 越界钳制：VBox 会随窗口大小改 guest 分辨率，坐标必须落在屏内
            ix = max(5, min(ix, sw - 5))
            iy = max(5, min(iy, sh - 20))
            print("     窗口 %d,%d %dx%d ｜ 屏幕 %dx%d ｜ 点击 %d,%d" % (wx, wy, ww, wh, sw, sh, ix, iy))
            run(c, ENV + "xdotool mousemove %d %d; sleep 0.3; xdotool click 1; sleep 0.8"
                % (ix, iy), t=60)

        if is_ascii(text):
            vbox("keyboardputstring", text)
        else:
            # 中文：写剪贴板 → Ctrl+V
            b64 = base64.b64encode(text.encode("utf-8")).decode()
            run(c, ENV + "echo " + b64 + " | base64 -d > /tmp/qqmsg.txt", t=30)
            run(c, ENV + "pkill xclip 2>/dev/null; nohup xclip -selection clipboard -i /tmp/qqmsg.txt "
                         ">/dev/null 2>&1 & sleep 1", t=30)
            vbox("keyboardputscancode", *CTRL_V)
            time.sleep(0.6)

        if enter:
            time.sleep(0.4)
            vbox("keyboardputscancode", *ENTER)
        time.sleep(0.8)
        return True
    finally:
        c.close()


def shot(name="qq_send"):
    c = vm()
    try:
        run(c, ENV + "scrot -o /tmp/%s.png" % name, t=60)
        s = c.open_sftp()
        p = r"D:\\vision-work\_临时\%s.png" % name
        s.get("/tmp/%s.png" % name, p)
        s.close()
        return p
    finally:
        c.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("text")
    ap.add_argument("--enter", action="store_true")
    ap.add_argument("--no-focus", action="store_true")
    a = ap.parse_args()
    ok = send(a.text, enter=a.enter, focus=not a.no_focus)
    print("   发送%s：%s" % ("成功" if ok else "失败", a.text))
    print("   截图:", shot())
