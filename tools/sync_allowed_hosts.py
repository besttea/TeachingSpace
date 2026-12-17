#!/usr/bin/env python3
"""同步 TeachingSpace .env 的 ALLOWED_HOSTS / CSRF_TRUSTED_ORIGINS 为 mu01 当前网卡 IP。

pd0 / eno2 都是 DHCP/PPP 动态地址，地址一变 Django 就会 400 DisallowedHost。
本脚本：
  1. 读取 `ip -4 -o addr show scope global` 得到当前所有 IPv4；
  2. ALLOWED_HOSTS = 静态保留项 + 当前 IP；
     CSRF_TRUSTED_ORIGINS = 静态保留项 + http://<当前IP>:8000；
     动态段（10.180.0.0/16）里已不在网卡上的旧条目会被清掉，防止无限膨胀；
  3. 只有内容变化时才改写 .env（先写临时文件再原子替换，保留原权限）并重启 teaching-space；
  4. 重启后对每个当前 IP 用 Host 头做一次自检，打印 200/非200。

可重复执行（幂等）。要么以 root 运行（systemd timer / ppp ip-up 钩子），
要么以 zengke 运行并在末尾用 sudo 重启（脚本自动检测）。
"""
import os
import re
import subprocess
import sys
import time

ENV_PATH = "/home/zengke/apps/TeachingSpace/.env"
SERVICE = "teaching-space"
PORT = 8000

# 不属于网卡枚举、但必须保留的静态条目
STATIC_HOSTS = ["localhost", "127.0.0.1"]
STATIC_ORIGINS = ["http://localhost:8000", "http://127.0.0.1:8000"]

# 动态段：这些前缀的条目只跟随当前网卡，掉线即清理
DYNAMIC_PREFIXES = ("10.180.",)


def log(msg):
    print(f"[sync_allowed_hosts] {msg}", flush=True)


def current_ips():
    out = subprocess.run(
        ["ip", "-4", "-o", "addr", "show", "scope", "global"],
        capture_output=True, text=True, check=True,
    ).stdout
    ips = []
    for line in out.splitlines():
        # ppp0 是 "inet 10.180.47.174 peer 10.180.0.1/32"，第一个 IP 后面没有 /mask
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", line)
        if m:
            ips.append(m.group(1))
    # 稳定排序
    return sorted(set(ips))


def host_of(item):
    """从条目里抽出主机名/IP：既支持 'ip' 也支持 'http://ip:8000'。"""
    return item.split("://")[-1].split("/")[0].split(":")[0]


def merge(existing, dynamic_ips, static_items, as_origin=False):
    """保留静态项 + 当前动态 IP；清理不在网卡上的动态段旧条目。"""
    keep = []
    for item in existing:
        item = item.strip()
        if not item:
            continue
        if item in static_items:
            keep.append(item)
        elif host_of(item).startswith(DYNAMIC_PREFIXES):
            # 动态段：仅保留当前在线的
            if host_of(item) in dynamic_ips:
                keep.append(item)
        else:
            # 其它（如 11.11.11.100 这类静态内网）一律保留
            keep.append(item)
    for ip in sorted(dynamic_ips):
        item = f"http://{ip}:{PORT}" if as_origin else ip
        if item not in keep:
            keep.append(item)
    return keep


def main():
    ips = set(current_ips())
    if not ips:
        log("no global IPv4 found, abort")
        return 1

    lines = open(ENV_PATH, encoding="utf-8").read().splitlines()
    new_lines = []
    changed = False
    seen = set()

    for line in lines:
        m = re.match(r"^(ALLOWED_HOSTS|CSRF_TRUSTED_ORIGINS)=(.*)$", line)
        if not m:
            new_lines.append(line)
            continue
        key, old_val = m.group(1), m.group(2)
        seen.add(key)
        old_items = [x for x in old_val.split(",") if x.strip()]
        if key == "ALLOWED_HOSTS":
            items = merge(old_items, ips, STATIC_HOSTS, as_origin=False)
        else:
            items = merge(old_items, ips, STATIC_ORIGINS, as_origin=True)
        val = ",".join(items)
        if val != old_val:
            changed = True
            log(f"{key}: {old_val} -> {val}")
        new_lines.append(f"{key}={val}")

    # 缺行的情况补上
    if "ALLOWED_HOSTS" not in seen or "CSRF_TRUSTED_ORIGINS" not in seen:
        log("key missing in .env, abort (won't guess)")
        return 2

    if not changed:
        log("no change (IPs: %s)" % ",".join(sorted(ips)))
        return 0

    st = os.stat(ENV_PATH)
    tmp = ENV_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")
    os.chmod(tmp, st.st_mode & 0o777)
    try:
        os.chown(tmp, st.st_uid, st.st_gid)
    except PermissionError:
        pass
    os.replace(tmp, ENV_PATH)
    log("env updated, restarting %s" % SERVICE)

    cmd = ["systemctl", "restart", SERVICE]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    subprocess.run(cmd, check=True)
    time.sleep(3)

    rc = 0
    for ip in sorted(ips):
        # 直连本机服务并伪造 Host 头，确认 Django 不再报 400
        p = subprocess.run(
            ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
             "-H", f"Host: {ip}:{PORT}", "-m", "8",
             f"http://127.0.0.1:{PORT}/"],
            capture_output=True, text=True,
        )
        code = p.stdout.strip()
        log(f"self-check Host={ip} -> {code}")
        if code != "200":
            rc = 3
    return rc


if __name__ == "__main__":
    sys.exit(main())
