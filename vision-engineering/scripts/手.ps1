# Hand - generic keyboard/mouse injection for games (ASCII only on purpose)
# Games often use raw input: need SCANCODE keys, separate down/up, relative mouse moves.
#
# Usage examples:
#   powershell -NoProfile -File 手.ps1 -cmd pos
#   powershell -NoProfile -File 手.ps1 -cmd move -x 1200 -y 700
#   powershell -NoProfile -File 手.ps1 -cmd move_rel -dx 40 -dy -15
#   powershell -NoProfile -File 手.ps1 -cmd click -x 900 -y 500 -button left -downms 80
#   powershell -NoProfile -File 手.ps1 -cmd down -key w
#   powershell -NoProfile -File 手.ps1 -cmd up -key w
#   powershell -NoProfile -File 手.ps1 -cmd tap -key space -ms 60
#   powershell -NoProfile -File 手.ps1 -cmd drag -x 100 -y 100 -x2 900 -y2 600 -ms 500
#   powershell -NoProfile -File 手.ps1 -cmd seq -json '[{"t":"down","key":"w"},{"t":"sleep","ms":800},{"t":"up","key":"w"}]'
param(
  [Parameter(Mandatory=$true)][string]$cmd,
  [int]$x = 0, [int]$y = 0,
  [int]$x2 = 0, [int]$y2 = 0,
  [int]$dx = 0, [int]$dy = 0,
  [int]$ms = 0,
  [int]$downms = 60,
  [string]$button = "left",
  [string]$key = "",
  [string]$text = "",
  [string]$json = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class In2 {
  [DllImport("user32.dll", SetLastError=true)] public static extern uint SendInput(uint n, INPUT[] p, int size);
  [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint code, uint mapType);
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr v);
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT {
    public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT {
    public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Explicit)] public struct INPUTUNION {
    [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }
  [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public INPUTUNION u; }

  public const uint MOUSEEVENTF_MOVE=0x0001, MOUSEEVENTF_LEFTDOWN=0x0002, MOUSEEVENTF_LEFTUP=0x0004,
    MOUSEEVENTF_RIGHTDOWN=0x0008, MOUSEEVENTF_RIGHTUP=0x0010, MOUSEEVENTF_MIDDLEDOWN=0x0020,
    MOUSEEVENTF_MIDDLEUP=0x0040, MOUSEEVENTF_WHEEL=0x0800;
  public const uint KEYEVENTF_SCANCODE=0x0008, KEYEVENTF_KEYUP=0x0002;

  public static void Mouse(uint flag, int mdx=0, int mdy=0, uint data=0) {
    INPUT[] a = new INPUT[1];
    a[0].type = 0; a[0].u.mi = new MOUSEINPUT();
    a[0].u.mi.dx = mdx; a[0].u.mi.dy = mdy; a[0].u.mi.dwFlags = flag; a[0].u.mi.mouseData = data;
    SendInput(1, a, Marshal.SizeOf(typeof(INPUT)));
  }
  public static void KeyScan(ushort vk, bool up) {
    ushort sc = (ushort)MapVirtualKey(vk, 0);
    INPUT[] a = new INPUT[1];
    a[0].type = 1; a[0].u.ki = new KEYBDINPUT();
    a[0].u.ki.wVk = 0; a[0].u.ki.wScan = sc;
    a[0].u.ki.dwFlags = KEYEVENTF_SCANCODE | (up ? KEYEVENTF_KEYUP : 0);
    SendInput(1, a, Marshal.SizeOf(typeof(INPUT)));
  }
}
"@

try { [In2]::SetProcessDpiAwarenessContext([IntPtr](-4)) | Out-Null } catch {}

function SetPos([int]$px, [int]$py) {
  [System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point($px, $py)
}
function GetPos { $p = [System.Windows.Forms.Cursor]::Position; "{0},{1}" -f $p.X, $p.Y }

$vkmap = @{
  "enter"=0x0D; "esc"=0x1B; "space"=0x20; "tab"=0x09; "backspace"=0x08; "back"=0x08;
  "up"=0x26; "down"=0x28; "left"=0x25; "right"=0x27;
  "ctrl"=0x11; "shift"=0x10; "alt"=0x12; "win"=0x5B; "capslock"=0x14;
  "f1"=0x70; "f2"=0x71; "f3"=0x72; "f4"=0x73; "f5"=0x74; "f6"=0x75;
  "f7"=0x76; "f8"=0x77; "f9"=0x78; "f10"=0x79; "f11"=0x7A; "f12"=0x7B;
}
$btn = @{ "left"=@(0x0002,0x0004); "right"=@(0x0008,0x0010); "middle"=@(0x0020,0x0040) }

function VkOf([string]$k) {
  $k = $k.ToLower()
  if ($vkmap.ContainsKey($k)) { return [int]$vkmap[$k] }
  if ($k.Length -eq 1) { return [int][char]$k.ToUpper() }
  throw "unknown key: $k"
}

function Do-Action($a) {
  $t = $a.t
  switch ($t) {
    "move"     { SetPos ([int]$a.x) ([int]$a.y) }
    "move_rel" { [In2]::Mouse(0x0001, [int]$a.dx, [int]$a.dy) }
    "click"    {
      if ($null -ne $a.x) { SetPos ([int]$a.x) ([int]$a.y) }
      $b = if ($a.button) { $a.button } else { "left" }
      $d,$u = $btn[$b]
      [In2]::Mouse($d); $dm = if ($a.downms) { [int]$a.downms } else { 60 }; Start-Sleep -Milliseconds $dm; [In2]::Mouse($u)
    }
    "down"  { [In2]::KeyScan([uint16](VkOf $a.key), $false) }
    "up"    { [In2]::KeyScan([uint16](VkOf $a.key), $true) }
    "tap"   {
      [In2]::KeyScan([uint16](VkOf $a.key), $false)
      Start-Sleep -Milliseconds $(if ($a.ms) { [int]$a.ms } else { 60 })
      [In2]::KeyScan([uint16](VkOf $a.key), $true)
    }
    "sleep" { Start-Sleep -Milliseconds ([int]$a.ms) }
    "wheel" { [In2]::Mouse(0x0800, 0, 0, [uint32]([int]$a.dy)) }
    default { throw "unknown action: $t" }
  }
}

switch ($cmd) {
  "pos"   { Write-Output (Get-Pos) }
  "move"  { SetPos $x $y; Write-Output ("moved {0},{1}" -f (Get-Pos)) }
  "move_rel" { [In2]::Mouse(0x0001, $dx, $dy); Write-Output ("rel {0},{1} -> {2}" -f $dx, $dy, (Get-Pos)) }
  "click" {
    SetPos $x $y
    $d,$u = $btn[$button]
    [In2]::Mouse($d); Start-Sleep -Milliseconds $downms; [In2]::Mouse($u)
    Write-Output ("clicked {0},{1} {2} down={3}ms" -f $x, $y, $button, $downms)
  }
  "double" {
    SetPos $x $y
    $d,$u = $btn[$button]
    for ($i=0; $i -lt 2; $i++) { [In2]::Mouse($d); Start-Sleep -Milliseconds 30; [In2]::Mouse($u); Start-Sleep -Milliseconds 60 }
    Write-Output ("double {0},{1}" -f $x, $y)
  }
  "drag" {
    SetPos $x $y; Start-Sleep -Milliseconds 40
    [In2]::Mouse(0x0002)
    $steps = if ($ms -gt 0) { [Math]::Max(8, [int]($ms / 16)) } else { 1 }
    $sx = $x; $sy = $y
    for ($i=1; $i -le $steps; $i++) {
      SetPos ([int]($sx + ($x2-$sx)*$i/$steps)) ([int]($sy + ($y2-$sy)*$i/$steps))
      Start-Sleep -Milliseconds ([int](($ms -as [int]) / $steps))
    }
    [In2]::Mouse(0x0004)
    Write-Output ("dragged {0},{1} -> {2},{3} in {4}ms" -f $x, $y, $x2, $y2, $ms)
  }
  "wheel" { [In2]::Mouse(0x0800, 0, 0, [uint32]$dy); Write-Output ("wheel {0}" -f $dy) }
  "down"  { [In2]::KeyScan([uint16](VkOf $key), $false); Write-Output ("down {0}" -f $key) }
  "up"    { [In2]::KeyScan([uint16](VkOf $key), $true);  Write-Output ("up {0}" -f $key) }
  "tap"   {
    [In2]::KeyScan([uint16](VkOf $key), $false)
    Start-Sleep -Milliseconds $(if ($ms -gt 0) { $ms } else { 60 })
    [In2]::KeyScan([uint16](VkOf $key), $true)
    Write-Output ("tap {0}" -f $key)
  }
  "hold"  {
    [In2]::KeyScan([uint16](VkOf $key), $false)
    Start-Sleep -Milliseconds ($(if ($ms -gt 0) { $ms } else { 500 }))
    [In2]::KeyScan([uint16](VkOf $key), $true)
    Write-Output ("hold {0} {1}ms" -f $key, $ms)
  }
  "type"  { [System.Windows.Forms.SendKeys]::SendWait($text); Write-Output ("typed {0} chars" -f $text.Length) }
  "seq"   {
    $actions = $json | ConvertFrom-Json
    $n = 0
    foreach ($a in $actions) { Do-Action $a; $n++ }
    Write-Output ("seq done: {0} actions" -f $n)
  }
  "smoke" {
    # self test: tap space, move_rel, click without coordinates
    [In2]::KeyScan([uint16](VkOf "space"), $false); Start-Sleep -Milliseconds 40; [In2]::KeyScan([uint16](VkOf "space"), $true)
    [In2]::Mouse(0x0001, 5, 0); Start-Sleep -Milliseconds 20; [In2]::Mouse(0x0001, -5, 0)
    Write-Output ("smoke ok | pos={0}" -f (Get-Pos))
  }
  default { throw "unknown cmd: $cmd" }
}
