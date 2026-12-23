# 酒鬼女神军师 · 开局目标选择（普通 / 超醉）
# 由插件在「检测到新对局」时弹出；10 秒不选 = 普通；只写 goal.json，不进聊天/记忆。
param([int]$Seconds = 10)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

# 有些全屏游戏会盖住普通 TopMost，这里强制 HWND_TOPMOST + 置前
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class Win32Helper {
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    public static void ForceTop(IntPtr h) {
        SetWindowPos(h, new IntPtr(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040);
        SetForegroundWindow(h);
    }
}
"@

$pluginDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$goalFile = Join-Path $pluginDir 'goal.json'
$script:choice = '普通'
$script:left = $Seconds

$form = New-Object System.Windows.Forms.Form
$form.Text = '酒鬼女神 · 这局目标'
$form.FormBorderStyle = 'FixedToolWindow'
$form.StartPosition = 'Manual'
$form.TopMost = $true
$form.Width = 330
$form.Height = 170
$form.BackColor = [System.Drawing.Color]::FromArgb(24, 22, 32)

$wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$form.Left = [int]($wa.Width / 2 - $form.Width / 2)
$form.Top = [int]($wa.Height * 0.55)

$title = New-Object System.Windows.Forms.Label
$title.Text = '这局怎么打？'
$title.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 13, [System.Drawing.FontStyle]::Bold)
$title.ForeColor = [System.Drawing.Color]::FromArgb(255, 210, 230)
$title.AutoSize = $true
$title.Left = 18
$title.Top = 12
$form.Controls.Add($title)

$hint = New-Object System.Windows.Forms.Label
$hint.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
$hint.ForeColor = [System.Drawing.Color]::FromArgb(170, 175, 195)
$hint.AutoSize = $true
$hint.Left = 18
$hint.Top = 46
$hint.Text = "$Seconds 秒不选默认：普通"
$form.Controls.Add($hint)

$btnNormal = New-Object System.Windows.Forms.Button
$btnNormal.Text = '普通'
$btnNormal.Width = 132
$btnNormal.Height = 42
$btnNormal.Left = 18
$btnNormal.Top = 84
$btnNormal.FlatStyle = 'Flat'
$btnNormal.BackColor = [System.Drawing.Color]::FromArgb(60, 60, 78)
$btnNormal.ForeColor = [System.Drawing.Color]::White
$btnNormal.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 11)
$btnNormal.Add_Click({ $script:choice = '普通'; $form.Close() })
$form.Controls.Add($btnNormal)

$btnOver = New-Object System.Windows.Forms.Button
$btnOver.Text = '超醉'
$btnOver.Width = 132
$btnOver.Height = 42
$btnOver.Left = 168
$btnOver.Top = 84
$btnOver.FlatStyle = 'Flat'
$btnOver.BackColor = [System.Drawing.Color]::FromArgb(196, 60, 110)
$btnOver.ForeColor = [System.Drawing.Color]::White
$btnOver.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 11, [System.Drawing.FontStyle]::Bold)
$btnOver.Add_Click({ $script:choice = '超醉'; $form.Close() })
$form.Controls.Add($btnOver)

$form.Add_Shown({ [Win32Helper]::ForceTop($form.Handle) })

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 1000
$timer.Add_Tick({
    $script:left--
    if ($script:left -le 0) {
        $form.Close()
    } else {
        $hint.Text = "$($script:left) 秒不选默认：普通"
    }
})
$timer.Start()

[void]$form.ShowDialog()
$timer.Stop()

try {
    $json = @{ mode = $script:choice } | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($goalFile, $json, (New-Object System.Text.UTF8Encoding($false)))
} catch {
}
