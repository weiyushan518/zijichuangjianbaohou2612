#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import ctypes
import os
import random
import re
import subprocess
import sys
import time
import requests
from seleniumbase import SB

# 环境变量配置
EMAIL = os.environ.get("EMAIL") or ""
PASSWORD = os.environ.get("PASSWORD") or ""
SERVER_ID = (os.environ.get("SERVER_ID") or "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""

BASE_URL = "https://panel.enzonic.com"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD，脚本终止。")
    sys.exit(1)


def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")


def format_notification(status: str, extra: str = "", error: str = "", online_time: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if "@" in EMAIL:
        name, domain = EMAIL.split("@", 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + "****"

    lines = [
        "🇬🇧 Enzonic 自动保活通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
        f"🖥️ 服务器ID: {SERVER_ID or '自动识别/未获取'}",
    ]
    if online_time:
        lines.append(f"⏳ 剩余在线: {online_time}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 执行时间: {now}")
    return "\n".join(lines)


def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default


def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])


TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
var hr = hit.getBoundingClientRect();
return {cx: Math.round(hr.x + 30), cy: Math.round(hr.y + hr.height / 2)};
"""


def wait_turnstile_present(sb, timeout=8):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False


def _activate_window():
    if os.name == "nt":
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--class", cls],
                capture_output=True,
                text=True,
                timeout=3,
            )
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(
                    ["xdotool", "windowactivate", "--sync", wids[0]],
                    timeout=3,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(
            ["xdotool", "getactivewindow", "windowactivate"],
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def _windows_mouse_click(x: int, y: int):
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass


def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return
    _activate_window()
    try:
        subprocess.run(
            ["xdotool", "mousemove", "--sync", str(x), str(y)],
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")


def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""


def _click_turnstile(sb, locate_timeout=10) -> bool:
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标，打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        wi = js(
            sb,
            "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
            " window.outerHeight + '|' + window.innerHeight;",
            "",
        )
        parts = str(wi).split("|")
        sx, sy = int(parts[0] or 0), int(parts[1] or 0)
        bar = int(parts[2] or 800) - int(parts[3] or 768)
        ax = int(coords["cx"]) + sx
        ay = int(coords["cy"]) + sy + bar
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay})")
        _xdotool_click(ax, ay)
        time.sleep(3)
        return True
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False


def click_turnstile(sb) -> bool:
    if _click_turnstile(sb):
        return True
    coords = js(sb, TS_COORDS_JS)
    if coords:
        try:
            if hasattr(sb, "cdp") and hasattr(sb.cdp, "gui_click_x_y"):
                print(f"🖱️ 坐标点击 Turnstile ({coords['cx']},{coords['cy']})")
                sb.cdp.gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                return True
        except Exception as e:
            print(f"⚠️ 坐标点击失败: {e}")
    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "click_captcha"):
            print("🖱️ 兜底调用 cdp 点击 ...")
            sb.cdp.click_captcha()
            return True
        print("⚠️ 当前 SeleniumBase 版本无 sb.cdp.click_captcha")
    except Exception as e:
        print(f"⚠️ click_captcha 出错: {e}")
    return False


def solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=8) -> bool:
    if turnstile_token(sb):
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        if time.time() >= next_click:
            clicks += 1
            print(f"🖱️ 第 {clicks} 次点击 Turnstile 验证框...")
            click_turnstile(sb)
            next_click = time.time() + 10 + random.uniform(0, 3)
        time.sleep(2)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok


def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=8)


def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()


def extract_online_time(page_text: str) -> str:
    match = re.search(r"stays\s+online\s+for\s+([^\.\n]+)", page_text, re.I)
    return match.group(1).strip() if match else ""


def detect_server_id(sb) -> str:
    return str(
        js(
            sb,
            """
            var links = Array.from(document.querySelectorAll('a[href]'));
            for (var i = 0; i < links.length; i++) {
                var h = links[i].getAttribute('href') || '';
                var m = h.match(/\\/(?:server|s)\\/([a-zA-Z0-9_-]+)/);
                if (m) return m[1];
            }
            var m2 = location.pathname.match(/\\/(?:server|s)\\/([a-zA-Z0-9_-]+)/);
            return m2 ? m2[1] : '';
            """,
            "",
        )
    ).strip()


def main():
    global SERVER_ID

    print("#" * 25)
    print("   Enzonic 自动保活")
    print("#" * 25)

    is_proxy = os.environ.get("IS_PROXY", "false").lower() == "true"
    proxy_server = (os.environ.get("PROXY_SERVER") or "").strip() or "http://127.0.0.1:1080"
    headless = os.environ.get("HEADLESS", "false").lower() == "true"

    sb_kwargs = {"uc": True, "headless": headless, "locale_code": "en-US"}
    if is_proxy:
        print(f"🔗 挂载代理: {proxy_server}")
        sb_kwargs["proxy"] = proxy_server
    else:
        print("🍭 未使用代理，直连访问")

    with SB(**sb_kwargs) as sb:
        try:
            ip = get_current_ip(proxy_server if is_proxy else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")

        login_ok = False
        print("🚀 启动浏览器...")
        try:
            print(f"🌐 访问 {BASE_URL}/login")
            sb.open(f"{BASE_URL}/login")
            sb.wait_for_ready_state_complete()
            sb.sleep(5)

            if wait_turnstile_present(sb, timeout=6):
                handle_turnstile(sb)

            email_selector = 'input[type="email"], input[name*="email"], input[name*="user"]'
            sb.wait_for_element_visible(email_selector, timeout=15)
            print("📧 填写邮箱...")
            sb.input(email_selector, EMAIL)
            sb.sleep(1)
            print("🔑 填写密码...")
            sb.input('input[type="password"]', PASSWORD)
            sb.sleep(2)

            if wait_turnstile_present(sb, timeout=6):
                if not handle_turnstile(sb):
                    print("❌ 登录界面的 Turnstile 验证失败，尝试兜底点击...")
                    try:
                        sb.cdp.click_captcha()
                        sb.sleep(4)
                    except Exception as e:
                        print(f"⚠️ 兜底点击失败: {e}")
            else:
                print("ℹ️ 登录页未检测到 Turnstile")

            sb.sleep(1)
            sb.click('button[type="submit"]')
            print("🖱️ 已提交登录按钮")
            sb.sleep(8)
            sb.wait_for_ready_state_complete()

            target_url = f"{BASE_URL}/server/{SERVER_ID}/console" if SERVER_ID else BASE_URL
            print(f"🌐 跳转控制台: {target_url}")
            sb.open(target_url)
            sb.wait_for_ready_state_complete()
            sb.sleep(5)

            current_url = sb.get_current_url()
            if not SERVER_ID:
                detected_id = detect_server_id(sb)
                if detected_id:
                    SERVER_ID = detected_id
                    print(f"🔎 自动识别到 SERVER_ID: {SERVER_ID}")
                    console_url = f"{BASE_URL}/server/{SERVER_ID}/console"
                    if f"/server/{SERVER_ID}" not in current_url:
                        sb.open(console_url)
                        sb.wait_for_ready_state_complete()
                        sb.sleep(4)
                        current_url = sb.get_current_url()
                else:
                    print("⚠️ 未自动识别到 SERVER_ID，继续检查当前页面")

            current_title = sb.get_title()
            print(f"📝 当前URL: {current_url}, Title: {current_title}")

            if "/login" not in current_url and (SERVER_ID or "enzonic" in current_url.lower()):
                login_ok = True
                print("✅ 登录成功，当前已到达 Enzonic 控制台")
            else:
                print(f"❌ 登录后仍未到达控制台，当前URL: {current_url}")
        except Exception as e:
            print(f"❌ 登录过程异常: {type(e).__name__}: {str(e)[:150]}")

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error="Enzonic 登录失败，未进入控制台"))
            return

        sb.sleep(3)
        try:
            page_text = sb.get_page_text()
        except Exception:
            page_text = sb.get_page_source()
        before_time = extract_online_time(page_text)
        print(f"⏳ 点击前剩余在线时长: {before_time or '未提取到'}")

        keep_clicked = False
        possible_selectors = [
            'button:contains("Keep online")',
            'a:contains("Keep online")',
            '//*[normalize-space(text())="Keep online"]',
            '//*[contains(text(), "Keep online")]',
        ]
        for selector in possible_selectors:
            try:
                if sb.is_element_visible(selector):
                    sb.click(selector)
                    keep_clicked = True
                    print(f"✅ 已点击 Keep online 按钮 ({selector})")
                    break
            except Exception:
                pass

        if keep_clicked:
            sb.sleep(5)
            if wait_turnstile_present(sb, timeout=6):
                if not handle_turnstile(sb):
                    print("❌ Keep online 后的 Turnstile 验证失败，尝试兜底点击...")
                    try:
                        sb.cdp.click_captcha()
                        sb.sleep(4)
                    except Exception as e:
                        print(f"⚠️ 兜底点击失败: {e}")

            sb.sleep(3)
            sb.refresh()
            sb.wait_for_ready_state_complete()
            sb.sleep(4)

            try:
                new_page_text = sb.get_page_text()
            except Exception:
                new_page_text = sb.get_page_source()
            after_time = extract_online_time(new_page_text)
            print(f"⏳ 点击后剩余在线时长: {after_time or '未提取到'}")

            send_telegram_message(
                format_notification(
                    "✅ 保活成功",
                    extra=f"⏳ 保活前: {before_time or '未知'}\n⏳ 保活后: {after_time or '未知'}",
                    online_time=after_time or before_time or "（未获取到）",
                )
            )
        else:
            print("⚠️ 未找到 Keep online 按钮")
            send_telegram_message(
                format_notification(
                    "⚠️ 未找到 Keep online 按钮",
                    extra="可能已点过保活或页面结构有变化，请登录面板确认",
                    online_time=before_time or "（未获取到）",
                )
            )

        print("🏁 脚本执行完毕")


if __name__ == "__main__":
    main()
