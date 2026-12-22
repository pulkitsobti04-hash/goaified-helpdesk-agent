# IT Wi-Fi, Corporate Laptop & Hardware Troubleshooting Runbook

## 1. Corporate Office Wi-Fi Setup & Drops
- Connect to **`Atlas-Corp-5G`** using your Okta email and password (**WPA3-Enterprise / 802.1X**). Guest devices and personal phones must use `Atlas-Guest` (daily passcode displayed at reception).
- If corporate Wi-Fi drops frequently or shows "No Internet" on macOS/Windows:
  1. Forget `Atlas-Corp-5G` and re-authenticate with your Okta credentials (especially after a password rotation).
  2. Disable **Private Wi-Fi Address / MAC Randomization** for `Atlas-Corp-5G` so the RADIUS certificate binds cleanly.
  3. Flush local DNS cache (`sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder` on macOS, or `ipconfig /flushdns` on Windows).
  4. Toggle off IPv6 if using WireGuard VPN simultaneously over office or home broadband.

## 2. Corporate Laptop Performance, Battery & Display Issues
- **External Monitor / USB-C Hub not detecting:** Power-cycle the Dell UltraSharp monitor for 15 seconds, plug directly into the left Thunderbolt port, and confirm macOS DisplayLink / firmware is updated.
- **Overheating or High Fan Noise:** Check Activity Monitor / Task Manager for runaway Docker containers or browser tabs; cap Docker Desktop memory at **8 GB** on 16 GB laptops.
- **Battery Health below 80% or Hardware Fault:** Open a `High` priority IT ticket with your laptop Asset ID (`AST-xxx`); IT replaces faulty laptops within **24 business hours** and ships a loaner machine for remote staff.

## 3. IT Support SLAs & Escalation
- **Urgent (Lost laptop, phishing, production lockout):** Response within **15 minutes**, 24/7 via `security@company.internal` or Urgent ticket.
- **High (Laptop won't boot, VPN/Wi-Fi blocking work, Okta lockout):** Response within **2 business hours**.
- **Medium / Low (Software licenses, peripheral requests, monitor stands):** Response within **4–24 business hours**.
