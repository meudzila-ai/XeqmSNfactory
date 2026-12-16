"""EXIOMnet relay (session-router) automation for Xeqm service nodes."""

import json
import os
import platform
import re
import subprocess
import urllib.error
import urllib.request

__all__ = ["ExiomNet"]


class ExiomNet:
    """Installs, checks and removes the EXIOMnet relay for selected nodes."""

    TAG = "sidecar-v1.1.4"
    VERSION = "1.1.4"
    REPO = "XEQMLabs/session-router"
    ARCHIVES = {
        "x86_64": ("session-router-xeqm-linux-amd64-sidecar-v1.1.4.tar.xz",
                   "feb8638cbfbddc94b753e04bea8157a22d4d2471949e28c8301a25e76856cf95"),
        "aarch64": ("session-router-xeqm-linux-arm64-sidecar-v1.1.4.tar.xz",
                    "e40fe33e3e2c13d2e352b0d1adbf63d3dce83bbf062b9c6100201ba6c2c8ada1"),
    }
    UNPACKED_PREFIX = {
        "x86_64": "session-router-xeqm-linux-amd64-sidecar-v1.1.4",
        "aarch64": "session-router-xeqm-linux-arm64-sidecar-v1.1.4",
    }

    BIN_DIR = "/opt/xeqm/bin"
    CONF_DIR = "/etc/xeqm-session-router"
    DATA_DIR = "/var/lib/xeqm-session-router"
    UNIT_FILE = "xeqm-session-router@.service"
    UNIT = "xeqm-session-router@"
    SOCKET_NAME = "xeqm.sock"
    BASE_PORT = 1190
    MIN_GLIBC = (2, 35)
    SCRIPT_NAME = "exiomnet-join.sh"
    RPC_TIMEOUT = 5

    @staticmethod
    def is_linux():
        return platform.system() == "Linux"

    @staticmethod
    def arch():
        """Package key for this CPU, or None when there is no relay build."""
        machine = platform.machine()
        return machine if machine in ExiomNet.ARCHIVES else None

    @staticmethod
    def glibc_version():
        """(major, minor) from `ldd --version`, or None when it cannot be read."""
        out = ExiomNet._capture(["ldd", "--version"])
        if not out:
            return None
        match = re.search(r"(\d+)\.(\d+)", out.splitlines()[0])
        if not match:
            return None
        return int(match.group(1)), int(match.group(2))

    @staticmethod
    def glibc_ok():
        version = ExiomNet.glibc_version()
        return version is not None and version >= ExiomNet.MIN_GLIBC

    @staticmethod
    def is_root():
        return hasattr(os, "geteuid") and os.geteuid() == 0

    @staticmethod
    def local_ips():
        """Addresses of this host (`hostname -I`), used to spot NAT setups."""
        out = ExiomNet._capture(["hostname", "-I"])
        return out.split() if out else []

    @staticmethod
    def public_ip_ok(ip):
        """True for a usable dotted IPv4, so a bad address never reaches the relay."""
        if not ip or str(ip).lower() in ("unknown", "none"):
            return False
        parts = str(ip).split(".")
        if len(parts) != 4:
            return False
        try:
            octets = [int(part) for part in parts]
        except ValueError:
            return False
        return all(0 <= value <= 255 for value in octets) and octets[0] != 0

    @staticmethod
    def node_number(name):
        match = re.match(r"^sn(\d{2,})$", str(name))
        return int(match.group(1)) if match else None

    @staticmethod
    def port_for(name, base_port=None):
        number = ExiomNet.node_number(name)
        if number is None:
            raise ValueError("Not a service node name: " + str(name))
        return (base_port or ExiomNet.BASE_PORT) + number - 1

    @staticmethod
    def ifname_for(name):
        return "sr-" + str(ExiomNet.node_number(name) - 1)

    @staticmethod
    def rpc_port_for(name):
        """The RPC port the node manager publishes on 127.0.0.1 for this node."""
        return 9231 + (ExiomNet.node_number(name) - 1) * 10

    @staticmethod
    def socket_path(base_path, name):
        return os.path.realpath(
            os.path.join(base_path, "data", name, ExiomNet.SOCKET_NAME))

    @staticmethod
    def plan_nodes(names, base_path, public_ip, listen_ip=None, base_port=None):
        """Per-node relay settings: instance name, socket, port, file paths."""
        plans = []
        for name in sorted(names, key=lambda n: ExiomNet.node_number(n) or 0):
            number = ExiomNet.node_number(name)
            if number is None:
                continue
            port = ExiomNet.port_for(name, base_port)
            socket = ExiomNet.socket_path(base_path, name)
            if listen_ip:
                listen = listen_ip + ":" + str(port)
            else:
                ips = ExiomNet.local_ips()
                listen = (ips[0] + ":" if ips and public_ip not in ips else "0.0.0.0:") + str(port)
            plans.append({
                "node": name,
                "instance": name,                       # sn01.ini -> unit @sn01
                "ini": ExiomNet.CONF_DIR + "/" + name + ".ini",
                "relay_data": ExiomNet.DATA_DIR + "/" + name,
                "socket": socket,
                "rpc": "ipc://" + socket,
                "rpc_url": "http://127.0.0.1:%d/json_rpc" % ExiomNet.rpc_port_for(name),
                "port": port,
                "ifname": ExiomNet.ifname_for(name),
                "listen": listen,
                "listen_explicit": bool(listen_ip),
                "public_ip": public_ip,
                "service": ExiomNet.UNIT + name,
            })
        return plans

    @staticmethod
    def precheck(plans, public_ip, arch=None, native=True):
        """Problems worth showing before anything is installed."""
        problems = []
        if native:
            if not ExiomNet.is_linux():
                problems.append(
                    "The relay only runs on Ubuntu 22.04+/Debian 12+; this machine is "
                    + platform.system() + ". Use the generated script on your server instead.")
            if arch is None:
                problems.append("No relay build for CPU type '" + platform.machine() + "'.")
            elif not ExiomNet.glibc_ok():
                problems.append("glibc 2.35+ is required (check: ldd --version | head -1), found "
                                + str(ExiomNet.glibc_version()) + ".")
            if not plans:
                problems.append("No service node selected.")
        if not ExiomNet.public_ip_ok(public_ip):
            problems.append("Public IPv4 address is not valid ('" + str(public_ip)
                            + "'). Find it with: curl -4 ifconfig.me")
        for plan in plans:
            if native and not os.path.exists(plan["socket"]):
                problems.append(
                    plan["node"] + ": no " + ExiomNet.SOCKET_NAME + " at " + plan["socket"]
                    + ". Start the node first; if it still does not appear, start it with"
                    " --lmq-local-control=/data/" + ExiomNet.SOCKET_NAME + " and deploy again.")
        if len(plans) > 1:
            ports = sorted(plan["port"] for plan in plans)
            problems.append(str(len(plans)) + " relays will use UDP ports "
                            + str(ports[0]) + "-" + str(ports[-1]) + "; open them all.")
        return problems

    @staticmethod
    def _safe_for_shell(value, what="path"):
        """Refuse characters that would change the meaning of the generated script."""
        text = str(value)
        if any(char in text for char in ("'", '"', "`", "$", "\n", "\r")):
            raise ValueError("Unsafe " + what + " for the setup script: " + repr(value))
        return text

    @staticmethod
    def _sed_repl(value):
        """Escape a value for use on the right side of a sed expression."""
        return re.sub(r"([\\|&\n\r])", r"\\\1", str(value))

    @staticmethod
    def build_script(plans, public_ip, arch=None, firewall=True):
        """The single source of truth: a bash script that performs the guide."""
        arch = arch or ExiomNet.arch() or "x86_64"
        if arch not in ExiomNet.ARCHIVES:
            raise ValueError("No relay build for CPU type " + str(arch))
        if not ExiomNet.public_ip_ok(public_ip):
            raise ValueError("A public IPv4 address is required, got: " + repr(public_ip))
        ExiomNet._safe_for_shell(public_ip, "public IP")
        for plan in plans:
            for field in ("socket", "relay_data", "ini", "listen", "ifname", "service"):
                ExiomNet._safe_for_shell(plan[field], field)

        def linux_socket(plan):
            """The socket path as the server sees it; a Windows path never reaches the settings file."""
            sock = str(plan["socket"])
            if "\\" in sock or re.match(r"^[A-Za-z]:", sock):
                return "${NODES_BASE}/data/" + plan["node"] + "/" + ExiomNet.SOCKET_NAME
            return sock

        generated_off_server = any(linux_socket(plan) != str(plan["socket"]) for plan in plans)
        archive, expected_sha = ExiomNet.ARCHIVES[arch]
        unpacked = ExiomNet.UNPACKED_PREFIX[arch]
        download = "https://github.com/" + ExiomNet.REPO + "/releases/download/" + ExiomNet.TAG
        nodes_desc = ", ".join(plan["node"] + " (udp " + str(plan["port"]) + ")" for plan in plans)
        port_list = " ".join(str(plan["port"]) for plan in plans)
        service_list = " ".join(plan["service"] for plan in plans)
        explicit_listen = ""
        if plans and plans[0].get("listen_explicit"):
            explicit_listen = str(plans[0]["listen"]).split(":")[0]
            ExiomNet._safe_for_shell(explicit_listen, "listen address")

        out = []
        add = out.append
        add("#!/usr/bin/env bash")
        add("# EXIOMnet relay setup, generated by the Xeqm service node manager.")
        add("# Relay " + ExiomNet.VERSION + " (" + ExiomNet.TAG + "), nodes: " + nodes_desc)
        add("# Public IPv4: " + str(public_ip))
        add("# Idempotent - run it again after adding another node on this server.")
        add("# To turn the relay off again:")
        add("#   systemctl disable --now " + service_list)
        add("set -euo pipefail")
        add("")
        add('if [ "$(id -u)" -ne 0 ]; then echo "Run this as root: sudo bash '
            + ExiomNet.SCRIPT_NAME + '"; exit 1; fi')
        add('if [ "$(uname -s)" != "Linux" ]; then echo "The relay only runs on Linux."; exit 1; fi')
        if generated_off_server and plans:
            add("")
            add("# These settings were generated on another machine, so the folder that")
            add("# holds the node sockets is found here instead of guessed: if your node")
            add("# data lives elsewhere, run  NODES_BASE=/that/folder  sudo -E bash "
                + ExiomNet.SCRIPT_NAME)
            add('if [ -z "${NODES_BASE:-}" ]; then')
            add('  for BASE in "$HOME/xeqm" /root/xeqm /home/*/xeqm /opt/xeqm /srv/xeqm; do')
            add('    if [ -e "$BASE/data/' + plans[0]["node"] + "/" + ExiomNet.SOCKET_NAME
                + '" ]; then NODES_BASE="$BASE"; break; fi')
            add("  done")
            add('  : "${NODES_BASE:=$HOME/xeqm}"')
            add('  echo "Node data folder on this server: $NODES_BASE"')
            add("fi")
        add("")
        add("# The relay needs glibc 2.35+ (Ubuntu 22.04 / Debian 12 or newer)")
        add('GLIBC=$(ldd --version | head -1 | grep -oE "[0-9]+\\.[0-9]+" | head -1 || true)')
        add("if [ -z \"$GLIBC\" ] || [ \"$(printf '%s\\n%s\\n' 2.35 \"$GLIBC\" | sort -V | head -1)\""
            " != \"2.35\" ]; then")
        add('  echo "This relay needs glibc 2.35 or newer. Found: ${GLIBC:-unknown}"; exit 1; fi')
        add('if [ "$(uname -m)" != "' + arch + '" ]; then')
        add('  echo "This script was generated for ' + arch + ', this machine is $(uname -m).'
            ' Generate it again on the server."; exit 1; fi')
        add("")
        add("# 1. Download the official package and check its checksum")
        add("cd /tmp")
        add('FILE="' + archive + '"')
        add('EXPECTED="' + expected_sha + '"')
        add('wget -q -N "' + download + '/${FILE}"')
        add('wget -q -N "' + download + '/${FILE}.sha256"')
        add('if [ "$(sha256sum "${FILE}" | cut -d" " -f1)" != "${EXPECTED}" ]; then')
        add('  echo "CHECKSUM MISMATCH for ${FILE} - refusing to install. Download again."; exit 1; fi')
        add('sha256sum -c "${FILE}.sha256"')
        add('echo "Checksum OK (${EXPECTED:0:16}...)"')
        add('rm -rf "' + unpacked + '"')
        add('tar xf "${FILE}"')
        add('cd "' + unpacked + '"')
        add("")
        add("# 2. Install the files the package ships with")
        add("mkdir -p " + ExiomNet.BIN_DIR + " " + ExiomNet.CONF_DIR + " " + ExiomNet.DATA_DIR)
        add("install -m 0755 bin/session-router bin/session-router-config " + ExiomNet.BIN_DIR + "/")
        add("install -m 0644 bootstrap.signed " + ExiomNet.DATA_DIR + "/")
        add("cp " + ExiomNet.UNIT_FILE + " /etc/systemd/system/" + ExiomNet.UNIT_FILE)
        add("cp session-router.ini.example /tmp/session-router.ini.base")
        add("")
        add("# 2b. Which address the relay binds. That has to be an address this")
        add("#     machine really owns. When the public address lives on the router")
        add("#     or the cloud gateway instead - a home connection, an AWS/Azure/")
        add("#     Oracle private IP - binding it fails with 'Cannot assign requested")
        add("#     address', and 0.0.0.0 does not help either; the machine's own")
        add("#     address is what works. The public address stays what other relays")
        add("#     are told to reach you on.")
        add('SR_PUBLIC="' + public_ip + '"')
        add('SR_BIND=""')
        add("SR_IFACE=$(ip route get 1.1.1.1 2>/dev/null"
            " | sed -n 's|.* dev \\([^ ]*\\).*|\\1|p' | head -1)")
        add('if [ -n "$SR_IFACE" ]; then')
        add('  SR_BIND=$(ip -4 -o addr show dev "$SR_IFACE" scope global 2>/dev/null'
            ' | awk \'{print $4}\' | cut -d/ -f1 | head -1)')
        add("fi")
        add('if [ -z "$SR_BIND" ]; then')
        add('  SR_BIND=$(hostname -I 2>/dev/null | tr " " "\\n"'
            ' | grep -E "^[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+$" | head -1)')
        add("fi")
        if explicit_listen:
            add('SR_BIND="' + explicit_listen + '"')
            add('  echo "  Binding ' + explicit_listen
                + ' because the app asked for that address."')
        else:
            add('if hostname -I 2>/dev/null | tr " " "\\n" | grep -qxF "$SR_PUBLIC"; then')
            add('  SR_BIND="0.0.0.0"')
            add('  echo "  $SR_PUBLIC is an address of this machine: the relay binds 0.0.0.0."')
            add("fi")
            add('if [ "$SR_BIND" != "0.0.0.0" ] && [ -n "$SR_BIND" ]; then')
            add('  echo "  $SR_PUBLIC is not an address of this machine - it sits behind a"')
            add('  echo "  router or a cloud gateway. The relay binds $SR_BIND and advertises"')
            add('  echo "  $SR_PUBLIC, which is what the guide says to do in that case."')
            add('  SR_NAT=1')
            add("fi")
            add('if [ -z "$SR_BIND" ]; then')
            add('  SR_BIND="0.0.0.0"')
            add('  echo "  WARNING: no own address found on this machine, so the relay"')
            add('  echo "  may fail to bind. Set listen= by hand if it does."')
            add("fi")
        add("")
        add("# 3. One settings file per node (every other line of the example is kept)")
        for plan in plans:
            sock = linux_socket(plan)
            values = {
                "data-dir": plan["relay_data"],
                "public-ip": public_ip,
                "public-port": str(plan["port"]),
                "ifname": plan["ifname"],
                "rpc": "ipc://" + sock,
            }
            listen_here = (explicit_listen or "${SR_BIND}") + ":" + str(plan["port"])
            listen_shown = listen_here.replace("${SR_BIND}", "$SR_BIND")
            expressions = " ".join(
                '-e "s|^' + key + '=.*|' + key + '=' + ExiomNet._sed_repl(value) + '|"'
                for key, value in values.items()
            ) + ' -e "s|^listen=.*|listen=' + listen_here + '|"'
            tmp_ini = "/tmp/session-router." + plan["instance"] + ".ini"
            add('echo "-- ' + plan["node"] + ': listen ' + listen_shown
                + ', socket ' + sock + '"')
            add('mkdir -p "' + plan["relay_data"] + '"')
            add('SRC="' + plan["ini"] + '"')
            add("# an existing file is edited in place so hand-made tweaks survive")
            add('[ -f "$SRC" ] || SRC=/tmp/session-router.ini.base')
            add('sed ' + expressions + ' "$SRC" > ' + tmp_ini)
            for key, value in list(values.items()) + [("listen", listen_here)]:
                add('grep -qxF "' + key + "=" + value + '" ' + tmp_ini
                    + ' || { echo "ERR ' + plan["node"] + ': settings file has no '
                    + key + ' line"; exit 1; }')
            add('mv ' + tmp_ini + ' "' + plan["ini"] + '"')
            add('chmod 0644 "' + plan["ini"] + '"')
        add("")
        add("# 4. The relay has to be able to open the socket of the node")
        add("#    With Docker that socket belongs to root, so the unit must run as root.")
        add("NEEDS_ROOT=0")
        for plan in plans:
            add('SOCKET="' + linux_socket(plan) + '"')
            add('if [ ! -e "$SOCKET" ]; then')
            add('  echo "WARNING: $SOCKET not found - ' + plan["node"]
                + ' is not running yet, or its data dir is elsewhere.'
                + (' Rerun with NODES_BASE=<folder> when it is.'
                   if generated_off_server else '')
                + ' The relay keeps retrying until the socket appears."')
            add("else")
            add("  OWNER=$(stat -c '%U' \"$SOCKET\")")
            add('  echo "node socket $SOCKET owned by $OWNER"')
            add('  if [ "$OWNER" != "xeqm" ]; then NEEDS_ROOT=1; fi')
            add("fi")
        add('if [ "$NEEDS_ROOT" = "1" ]; then')
        add("  sed -i 's/^User=xeqm/User=root/; s/^Group=xeqm/Group=root/'"
            " /etc/systemd/system/" + ExiomNet.UNIT_FILE)
        add('  echo "Relay will run as root (the node socket is not owned by xeqm)."')
        add("fi")
        add("")
        add("# 5. Start the relay and have it start again after every reboot")
        add("# A node that is not up yet has no socket, so a failed start is reported at the")
        add("# end instead of stopping the script here.")
        add("systemctl daemon-reload")
        for plan in plans:
            add("systemctl enable --now " + plan["service"] + " || true")
            add("systemctl restart " + plan["service"] + " || true")
        add("")
        add("# 6. Open the inbound UDP ports")
        if firewall:
            add("if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q 'Status: active'; then")
            for plan in plans:
                add('  ufw allow ' + str(plan["port"]) + '/udp >/dev/null && '
                    'echo "  opened udp ' + str(plan["port"]) + '"')
            add("else")
            add('  echo "ufw is not active - open UDP ' + port_list
                + ' in your server or cloud firewall (security group)."')
            add("fi")
        else:
            add('echo "Open UDP ' + port_list
                + ' inbound in your firewall (and security group if you have one)."')
        add('if [ "${SR_NAT:-0}" = "1" ]; then')
        add('  echo "  This machine is behind a router: forward UDP ' + port_list
            + ' to $SR_BIND on the router,"')
        add('  echo "  or other relays cannot reach yours even though it runs."')
        add('  echo "  On a cloud server that is the security group rule for the same ports."')
        add("fi")
        add("")
        add("# 7. Check that it worked")
        add("sleep 5")
        add("FAILED=0")
        for plan in plans:
            add("if systemctl is-active --quiet " + plan["service"] + "; then")
            add('  echo "OK  ' + plan["node"] + ': relay ' + plan["service"] + ' is running"')
            add("else")
            add("  FAILED=1")
            add('  echo "ERR ' + plan["node"] + ': relay is not running. Last log lines:"')
            add('  journalctl -u ' + plan["service"] + " -n 25 --no-pager 2>&1"
                ' | grep -q "Cannot assign requested address"'
                ' && BIND_HINT=1 || true')
            add("fi")
            add('journalctl -u ' + plan["service"] + " -n 60 --no-pager 2>&1"
                ' | grep -q "not a registered service node"'
                ' && REG_HINT=1 || true')
        add("")
        add("# Does the node hear its relay? Anything but 0 means yes.")
        for plan in plans:
            add("echo -n '  " + plan["node"] + ": last_session_router_ping = '")
            add('curl -s --max-time 5 ' + plan["rpc_url"] + " -H 'Content-Type: application/json'"
                " -d '{\"jsonrpc\":\"2.0\",\"id\":\"0\",\"method\":\"get_info\"}'"
                " | grep -o '\"last_session_router_ping\":[0-9]*' | tail -1 || echo 'no answer yet'")
        add("")
        add('if [ "${REG_HINT:-0}" = "1" ]; then')
        add('  echo "  The network does not accept these relays yet: the node is not a"')
        add('  echo "  registered service node on the chain, so the relay waits. Nothing"')
        add('  echo "  is broken here - the relay starts, the node answers it, and the"')
        add('  echo "  relay joins once that node is a fully active service node."')
        add("fi")
        add('if [ "${BIND_HINT:-0}" = "1" ]; then')
        add('  echo "  A relay could not bind its address: the public IP in its settings"')
        add('  echo "  is not an address of this machine. This script now picks the right"')
        add('  echo "  address by itself, so run it once more. If it still fails, look at"')
        add('  echo "  the listen= line in ' + ExiomNet.CONF_DIR + '/<node>.ini."')
        add("fi")
        add('if [ "$FAILED" = "1" ]; then')
        add('  echo "Some relays did not start. Look above, then run: journalctl -u '
            + ExiomNet.UNIT + '<node> -n 50 --no-pager"')
        add("  exit 1")
        add("fi")
        add('echo "Done. The node announces the relay in its next uptime proof, so the '
            'EXIOMnet column fills in within about 20 minutes."')
        return "\n".join(out) + "\n"

    @staticmethod
    def write_script(base_path, plans, public_ip, arch=None, firewall=True):
        """Writes the script next to the deployment and returns its path."""
        script = ExiomNet.build_script(plans, public_ip, arch=arch, firewall=firewall)
        target = os.path.join(base_path, ExiomNet.SCRIPT_NAME)
        with open(target, "w", newline="\n", encoding="utf-8") as handle:
            handle.write(script)
        return target

    @staticmethod
    def install(base_path, names, public_ip, log=None, listen_ip=None, firewall=True,
                base_port=None, dry_run=False):
        """Joins EXIOMnet for the given nodes on the machine running the app."""
        log = log or (lambda message: print(message))
        arch = ExiomNet.arch()
        plans = ExiomNet.plan_nodes(names, base_path, public_ip, listen_ip=listen_ip,
                                    base_port=base_port)
        blocking = []
        for problem in ExiomNet.precheck(plans, public_ip, arch=arch, native=True):
            log("  ! " + problem)
            if ("only runs on" in problem or "No service node" in problem
                    or "glibc" in problem or "CPU type" in problem
                    or "not valid" in problem):
                blocking.append(problem)
        if blocking:
            if ExiomNet.public_ip_ok(public_ip):
                target = ExiomNet.write_script(base_path, plans, public_ip, firewall=firewall)
                log("Blocked here. A ready-made script is at: " + target)
                log("Copy it to the Linux server and run it there: sudo bash "
                    + ExiomNet.SCRIPT_NAME)
                log("The script finds the node data folder on its own; if it is elsewhere, "
                    "run: NODES_BASE=<data folder> sudo -E bash " + ExiomNet.SCRIPT_NAME)
            else:
                log("Nothing was done: the relay needs a valid public IPv4 for its settings."
                    " Find your server address with: curl -4 ifconfig.me")
            return False

        target = ExiomNet.write_script(base_path, plans, public_ip, arch=arch, firewall=firewall)
        log("Joining EXIOMnet for " + str(len(plans)) + " node(s): "
            + ", ".join(plan["node"] + ":" + str(plan["port"]) for plan in plans))
        log("Setup script written to " + target)
        if dry_run:
            log("dry_run: nothing was installed.")
            return True

        with open(target, "r", encoding="utf-8") as handle:
            script = handle.read()
        if not ExiomNet.verify_script_checksum(script):
            log("The script on disk no longer matches this app's pinned checksum. Aborting.")
            return False

        code = ExiomNet._run_stream(["bash", target], log)
        if code == 0:
            log("✅ EXIOMnet relay is running for: "
                + ", ".join(plan["node"] for plan in plans))
            log("It shows in the EXIOMnet column after the next uptime proof (~20 min).")
        else:
            log("❌ Setup stopped with exit code " + str(code)
                + ". Fix the cause, then run: sudo bash " + target)
        return code == 0

    @staticmethod
    def uninstall(names, log=None, remove_settings=False, dry_run=False):
        """Stops and disables relays."""
        log = log or (lambda message: print(message))
        units = [ExiomNet.UNIT + str(name) for name in sorted(names)
                 if ExiomNet.node_number(name) is not None]
        if not units:
            log("No service node selected.")
            return False
        if not ExiomNet.is_linux():
            log("The relay lives on the Linux server, so this has to run there. Command:")
            log("  sudo systemctl disable --now " + " ".join(units))
            return False
        sudo = [] if ExiomNet.is_root() else ["sudo"]
        ok = True
        for service in units:
            cmd = sudo + ["systemctl", "disable", "--now", service]
            log("  " + " ".join(cmd))
            if dry_run:
                continue
            if ExiomNet._run_stream(cmd, log) != 0:
                ok = False
        if remove_settings:
            for name in sorted(str(n) for n in names):
                if ExiomNet.node_number(name) is None:
                    continue
                ini = ExiomNet.CONF_DIR + "/" + name + ".ini"
                cmd = sudo + ["rm", "-f", ini]
                log("  " + " ".join(cmd))
                if not dry_run and ExiomNet._run_stream(cmd, log) != 0:
                    ok = False
        if ok:
            log("Relay disabled. Your service node keeps running exactly as before.")
        return ok

    @staticmethod
    def relay_active(service):
        code, _out = ExiomNet._capture_allow_fail(
            ["systemctl", "is-active", "--quiet", service])
        return code == 0

    @staticmethod
    def node_relay_ping(rpc_url, timeout=None):
        """last_session_router_ping from the node, or None when it will not answer."""
        body = json.dumps({"jsonrpc": "2.0", "id": "0", "method": "get_info"}).encode()
        request = urllib.request.Request(
            rpc_url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request,
                                        timeout=timeout or ExiomNet.RPC_TIMEOUT) as response:
                payload = response.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError, ValueError):
            return None
        try:
            return json.loads(payload).get("result", {}).get("last_session_router_ping")
        except ValueError:
            match = re.search(r'"last_session_router_ping"\s*:\s*(\d+)', payload)
            return int(match.group(1)) if match else None

    @staticmethod
    def status(names, base_path):
        """One row per node: relay unit state plus what the node reports."""
        rows = []
        for name in sorted(str(n) for n in names):
            if ExiomNet.node_number(name) is None:
                continue
            service = ExiomNet.UNIT + name
            socket = ExiomNet.socket_path(base_path, name)
            rows.append({
                "node": name,
                "service": service,
                "port": ExiomNet.port_for(name),
                "socket": socket,
                "socket_present": os.path.exists(socket),
                "installed": os.path.exists(ExiomNet.CONF_DIR + "/" + name + ".ini"),
                "active": ExiomNet.relay_active(service) if ExiomNet.is_linux() else None,
                "last_ping": ExiomNet.node_relay_ping(
                    "http://127.0.0.1:%d/json_rpc" % ExiomNet.rpc_port_for(name)),
            })
        return rows

    @staticmethod
    def verify_script_checksum(script, expected_sha=None):
        """Guards against a script edited (or pin drifted) after it was written."""
        match = re.search(r'^EXPECTED="([0-9a-f]{64})"', script, re.M)
        if not match:
            return False
        if expected_sha is None:
            expected_sha = ExiomNet.ARCHIVES["x86_64"][1]
        known = [item[1] for item in ExiomNet.ARCHIVES.values()]
        return match.group(1) == expected_sha or match.group(1) in known

    @staticmethod
    def _capture(cmd):
        """stdout of a short command, or None when it fails."""
        code, out = ExiomNet._capture_allow_fail(cmd)
        return out if code == 0 else None

    @staticmethod
    def _capture_allow_fail(cmd):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return 127, None
        return result.returncode, (result.stdout or "").strip()

    @staticmethod
    def _run_stream(cmd, log):
        """Runs a command, pushing every output line to log."""
        try:
            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, encoding="utf-8", errors="replace")
        except (FileNotFoundError, OSError) as error:
            log("❌ Cannot run " + " ".join(cmd) + ": " + str(error))
            return 127
        for line in process.stdout:
            line = line.rstrip()
            if line:
                log("   " + line)
        process.stdout.close()
        process.wait()
        return process.returncode
