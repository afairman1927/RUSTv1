# =============================================================================
#  School/dismiss_disclaimer.ps1
#  -----------------------------------------------------------------------------
#  Sends PostMessage(Enter) and WM_CLOSE to any "Login Messages" window owned
#  by an ibgateway1 process. This dismisses the invisible/blank Java disclaimer
#  modal that gates every API connection on a fresh Gateway login.
#
#  Discovered 2026-06-10/11 - the disclaimer renders as an empty black box
#  with no visible button; clicking does nothing, but PostMessage(Enter) hits
#  the default-button accelerator and unblocks the API.
#
#  Returns: count of dialogs dismissed.
#  Safe to call when no dialog is present - returns 0.
# =============================================================================

Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public class DismissDisclaimer {
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumWindowsProc f, IntPtr l);
    delegate bool EnumWindowsProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    public static int Run() {
        int hit = 0;
        var pids = new HashSet<uint>();
        foreach (var pr in System.Diagnostics.Process.GetProcessesByName("ibgateway1")) pids.Add((uint)pr.Id);
        if (pids.Count == 0) return 0;
        EnumWindows((h, l) => {
            uint pp; GetWindowThreadProcessId(h, out pp);
            if (pids.Contains(pp)) {
                var sb = new StringBuilder(128); GetWindowText(h, sb, 128);
                var title = sb.ToString();
                if (title == "Login Messages" || title.Contains("Disclaim") || title.Contains("Notice")) {
                    // Send Enter (default-button accelerator), then WM_CLOSE as fallback
                    PostMessage(h, 0x100, (IntPtr)0x0D, IntPtr.Zero);   // WM_KEYDOWN VK_RETURN
                    PostMessage(h, 0x101, (IntPtr)0x0D, IntPtr.Zero);   // WM_KEYUP VK_RETURN
                    PostMessage(h, 0x100, (IntPtr)0x20, IntPtr.Zero);   // WM_KEYDOWN VK_SPACE
                    PostMessage(h, 0x101, (IntPtr)0x20, IntPtr.Zero);   // WM_KEYUP VK_SPACE
                    PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero);   // WM_CLOSE
                    hit++;
                }
            }
            return true;
        }, IntPtr.Zero);
        return hit;
    }
}
"@

$n = [DismissDisclaimer]::Run()
Write-Host ("[disclaimer] dismissed {0} dialog(s)" -f $n)
exit 0
