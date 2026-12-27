#!/usr/bin/env python3
"""
TP-Link ER605 (standalone mode, NOT Omada controller) WAN1 helper for Home Assistant.

Usage:
    python3 er605_wan1.py status       log in, read WAN1 status, log out (changes nothing)
    python3 er605_wan1.py reconnect    log in, press Disconnect then Connect on WAN1, wait until
                                       WAN1 has an address again, log out

Safety rules built in:
  * ONE login attempt per run, never a retry.
  * If a login fails (wrong password), a flag file is written and every later run refuses to try
    until you delete the flag file. The router locks logins after 9 failed attempts.
  * The admin password is never in this file. It is read from Home Assistant's secrets.yaml
    (key  er605_password:  and optionally  er605_user:  ), or from the ER605_PASSWORD
    environment variable.

Exit codes: 0 ok, 2 router/network problem, 3 login failed, 4 refused because of the flag file,
            5 reconnect did not bring WAN1 back.
Prints one line of JSON at the end so Home Assistant (or you) can read the result.

Tested on an ER605 showing "ER605 v2.30" in the web interface, standalone mode. A firmware update
may change the login and break this.
"""
import argparse
import http.cookiejar
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def page_rsa_encrypt(text, n_hex, e_hex):
    """Same maths as the router login page (encrypt.js: nopadding + RSAEncrypt).

    The text's bytes go at the FRONT of a block as long as the key, the rest filled with
    zeros (no random padding); that block is raised to e modulo n. The hex result is padded
    with leading zeros to 256 characters. Characters are encoded the way the page does it
    (plain ASCII is just its byte values).
    """
    n, e = int(n_hex, 16), int(e_hex, 16)
    size = (n.bit_length() + 7) >> 3
    units = [int.from_bytes(text.encode("utf-16-le")[i:i + 2], "little")
             for i in range(0, len(text.encode("utf-16-le")), 2)]
    ba = []
    for c in units:
        if c < 128:
            ba.append(c)
        elif c < 2048:
            ba += [(c & 63) | 128, (c >> 6) | 192]
        else:
            ba += [(c & 63) | 128, ((c >> 6) & 63) | 128, (c >> 12) | 224]
    if len(ba) > size:
        raise RouterError("password too long to encrypt")
    if ba and ba[0] >= 128:
        # the page's number routine would treat this as a negative number; not supported here
        raise RouterError("password must start with a plain ASCII character")
    ba += [0] * (size - len(ba))
    m = int.from_bytes(bytes(ba), "big")
    h = format(pow(m, e, n), "x")
    if len(h) & 1:
        h = "0" + h
    return h.zfill(256)

DEFAULT_BASE = "https://192.168.1.1"
SECRETS_PATH = "/config/secrets.yaml"
FLAG_PATH = "/config/er605_login_failed.flag"
WAN_ID = "1"


class RouterError(Exception):
    pass


class LoginFailed(Exception):
    pass


def read_secret(name, default=None):
    env = os.environ.get("ER605_" + name.upper())
    if env:
        return env
    try:
        with open(SECRETS_PATH, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^\s*er605_%s\s*:\s*(.*?)\s*$" % re.escape(name), line)
                if m:
                    v = m.group(1)
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                        v = v[1:-1]
                    return v
    except OSError:
        pass
    return default


class Router:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.stok = ""
        jar = http.cookiejar.CookieJar()
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # the ER605 uses a self-signed certificate
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar),
            urllib.request.HTTPSHandler(context=ctx),
        )

    def post(self, path, payload=None, raw=None):
        url = "%s/cgi-bin/luci/;stok=%s/%s" % (self.base, self.stok, path)
        if raw is not None:
            body = raw.encode()
        else:
            body = urllib.parse.urlencode(
                {"data": json.dumps(payload, separators=(",", ":"))}
            ).encode()
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Origin": self.base,
                "Referer": self.base + "/webpages/index.html",
            },
        )
        try:
            with self.opener.open(req, timeout=15) as r:
                raw = r.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as e:
            raise RouterError("cannot reach router: %s" % e)
        try:
            return json.loads(raw)
        except ValueError:
            raise RouterError("router sent something that is not JSON: %r" % raw[:200])

    # ---- login -------------------------------------------------------
    def login(self, username, password):
        # The login page's password field has withTimestamp=true: it encrypts
        #   password + "_" + <router uptime from locale?form=lang>
        loc = self.post("locale?form=lang", raw="operation=read")
        try:
            uptime = (loc.get("result") or {})["uptime"]
        except (KeyError, TypeError, AttributeError):
            raise RouterError("no uptime in locale reply: %r" % (loc,))
        keyreply = self.post("login?form=login", {"method": "get"})
        try:
            n_hex, e_hex = keyreply["result"]["password"][0:2]
        except (KeyError, TypeError, ValueError):
            raise RouterError("no public key in reply: %r" % (keyreply,))
        plaintext = "%s_%s" % (password, uptime)
        hexpw = page_rsa_encrypt(plaintext, n_hex, e_hex)
        reply = self.post(
            "login?form=login",
            {"method": "login", "params": {"username": username, "password": hexpw}},
        )
        code = str(reply.get("error_code"))
        if code != "0":
            # full reply (it never contains the password) so a failure can be diagnosed;
            # key_len/exp say what key the router gave us
            raise LoginFailed(
                "login refused: error_code=%s full_reply=%s key_hex_len=%d exp=%s pw_len=%d uptime=%s"
                % (code, json.dumps(reply, separators=(",", ":")), len(n_hex), e_hex, len(password), uptime)
            )
        stok = (reply.get("result") or {}).get("stok")
        if not stok:
            raise RouterError("login worked but no session code in reply: %r" % (reply,))
        self.stok = stok

    def logout(self):
        # Exact logout message not yet confirmed from a recording; failure here is harmless
        # (the session simply times out on the router).
        try:
            self.post("system?form=logout", {"method": "do", "params": {}})
        except RouterError:
            pass

    # ---- WAN1 --------------------------------------------------------
    def status(self):
        r = self.post(
            "admin/interface_wan?form=status",
            {"method": "get", "params": {"wan_id": WAN_ID, "proto": "dhcp"}},
        )
        if str(r.get("error_code")) != "0":
            raise RouterError("status error: %r" % (r,))
        return r.get("result") or {}

    def press(self, what):
        r = self.post(
            "admin/interface_wan?form=%s" % what,
            {"method": "set", "params": {"wan_id": WAN_ID}},
        )
        if str(r.get("error_code")) != "0":
            raise RouterError("%s error: %r" % (what, r))


def wan_up(st):
    return bool(st.get("ipaddr")) and st.get("t_isup") in (True, "true", 1, "1")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["status", "reconnect"])
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--flag", default=FLAG_PATH)
    ap.add_argument("--wait", type=int, default=60, help="seconds to wait for WAN1 after Connect")
    args = ap.parse_args()

    out = {"action": args.action, "ok": False}

    def finish(code, **kw):
        out.update(kw)
        print(json.dumps(out))
        sys.exit(code)

    if os.path.exists(args.flag):
        finish(4, error="refusing to log in: an earlier login failed; delete %s after checking the password" % args.flag)

    password = read_secret("password")
    username = read_secret("user", "admin")
    if not password:
        finish(2, error="no er605_password in secrets.yaml")

    rt = Router(args.base_url)
    try:
        try:
            rt.login(username, password)
        except LoginFailed as e:
            try:
                with open(args.flag, "w") as f:
                    f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), e))
            except OSError:
                pass
            finish(3, error=str(e))

        before = rt.status()
        out["before"] = {"up": wan_up(before), "has_address": bool(before.get("ipaddr"))}
        if args.action == "status":
            finish(0, ok=True)

        rt.press("disconnect")
        time.sleep(4)
        rt.press("connect")
        deadline = time.time() + args.wait
        after = {}
        while time.time() < deadline:
            time.sleep(3)
            after = rt.status()
            if wan_up(after):
                break
        out["after"] = {"up": wan_up(after), "has_address": bool(after.get("ipaddr"))}
        if wan_up(after):
            finish(0, ok=True)
        finish(5, error="WAN1 did not get an address within %d s" % args.wait)
    except RouterError as e:
        finish(2, error=str(e))
    finally:
        if rt.stok:
            rt.logout()


if __name__ == "__main__":
    main()
