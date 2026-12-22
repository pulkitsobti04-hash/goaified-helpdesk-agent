# IT Security, VPN & Access Policy

## 1. Password & Multi-Factor Authentication (MFA)
- All corporate accounts (Google Workspace, Slack, GitHub, Jira, VPN) require **hardware-backed or app-based MFA** (Okta Verify or Google Authenticator). SMS-only MFA is prohibited.
- Passwords must be at least **14 characters** long and stored in the company-provisioned 1Password vault.
- For password resets or locked accounts, employees must open an IT helpdesk ticket (`High` priority) or verify identity via live video call with IT Support.

## 2. Corporate VPN & Remote Access
- Accessing internal staging/production databases, internal dashboards, or admin panels from outside the office requires connecting to the **WireGuard Corporate VPN**.
- If the VPN disconnects frequently on macOS or Windows:
  1. Update the WireGuard client to v1.0.16 or newer.
  2. Switch the tunnel MTU setting to `1380`.
  3. Toggle off IPv6 on the active Wi-Fi adapter.
  4. If the issue persists, raise an IT ticket with category `IT` and attach your WireGuard logs.

## 3. Device Security & Software Installation
- Full-disk encryption (FileVault on macOS, BitLocker on Windows) and auto-lock after **5 minutes of inactivity** are mandatory.
- Installing unapproved browser extensions or third-party executables is prohibited. Request new software via an IT ticket (`Medium` priority); IT reviews requests within **2 business days**.

## 4. Security Incident Reporting
- Suspected phishing emails, lost laptops, or credential leaks must be reported to **security@company.internal** (or via an `Urgent` IT ticket) within **1 hour of discovery**.
- Lost or stolen laptops are remotely wiped by IT Security immediately upon confirmation.
