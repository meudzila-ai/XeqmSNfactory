"""Runs the same Docker commands on this PC or on a server over SSH."""

import os
import shlex
import shutil
import subprocess
import tempfile
import time

import colors

SSH_CONNECT_TIMEOUT = 10

PUBLIC_IP_URLS = ("https://api.ipify.org", "https://icanhazip.com", "https://v4.ident.me")


def looks_like_ipv4(text):
    """True for a plain dotted IPv4 address and nothing else."""
    parts = str(text or "").strip().split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not part.isdigit() or len(part) > 3 or not 0 <= int(part) <= 255:
            return False
    return True
FORWARD_BASE = 20000
FORWARD_SLOTS = 64


def _creationflags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def execute(argv, timeout=60, background=False, cwd=None):
    """Runs a command and always answers with a result, never with an exception."""
    argv = [str(part) for part in argv]
    if background:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=_creationflags())
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              errors="replace", creationflags=_creationflags(), cwd=cwd)
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "",
                                           "'" + argv[0] + "' was not found on this computer")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "",
                                           "timed out after " + str(timeout) + "s")
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 126, "", str(exc))


def unix_endings(text):
    """Docker and the relay read these files on Linux, so no Windows endings."""
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def stdout_of(result):
    return (result.stdout or "").strip() if result is not None else ""


def stderr_of(result):
    if result is None:
        return ""
    text = (result.stderr or "").strip()
    return text if text else (result.stdout or "").strip()


class LocalTransport:
    """Docker on the machine running this app."""

    kind = "local"
    ps_timeout = 5

    def __init__(self, name="LOCAL", color=None):
        self.name = name or "LOCAL"
        self.color = colors.normal(color) or colors.LOCAL_COLOR

    @property
    def label(self):
        return "this computer"

    @property
    def short(self):
        return "local"

    @property
    def identity(self):
        return "local"

    def describe(self):
        return "local"

    def work_dir(self, local_path=None):
        """Where this app keeps its files here — this computer has no second copy."""
        return local_path

    def mirror_name(self):
        """Filesystem-safe name used for the local notes about this target."""
        return "local"

    def run(self, argv, timeout=60, background=False, cwd=None):
        return execute(argv, timeout=timeout, background=background, cwd=cwd)

    def docker(self, args, timeout=60, cwd=None):
        return self.run(["docker"] + [str(part) for part in args], timeout=timeout, cwd=cwd)

    def host_command(self, argv, tty=False):
        """The command as a human can copy it into a terminal."""
        return [str(part) for part in argv]

    def write_text(self, text, target_path):
        parent = os.path.dirname(os.path.abspath(target_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(unix_endings(text))
        return target_path

    def upload(self, local_path, remote_path):
        if os.path.abspath(local_path) == os.path.abspath(remote_path):
            return subprocess.CompletedProcess(["copy"], 0, "", "")
        parent = os.path.dirname(os.path.abspath(remote_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copyfile(local_path, remote_path)
        return subprocess.CompletedProcess(["copy"], 0, "", "")

    def mkdir(self, path):
        try:
            os.makedirs(os.path.abspath(os.path.expanduser(str(path))), exist_ok=True)
            return subprocess.CompletedProcess(["mkdir"], 0, "", "")
        except OSError as exc:
            return subprocess.CompletedProcess(["mkdir"], 1, "", str(exc))

    def uid_gid(self):
        if os.name != "posix":
            return None
        user = execute(["id", "-u"], timeout=10)
        group = execute(["id", "-g"], timeout=10)
        try:
            return (int(stdout_of(user)), int(stdout_of(group)))
        except (TypeError, ValueError):
            return None

    def prepare_dir(self, path, uid_gid=None):
        target = os.path.abspath(os.path.expanduser(str(path)))
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as exc:
            return (False, "Could not create " + target + ": " + str(exc))
        if uid_gid and os.name == "posix":
            try:
                os.chown(target, uid_gid[0], uid_gid[1])
            except OSError as exc:
                return (True, "Created " + target + " but could not change its owner: " + str(exc))
        return (True, "")

    def alive(self):
        return self.docker(["info"], timeout=20).returncode == 0

    def probe(self):
        """What the machine can do, so a deploy can warn before it starts."""
        info = {"kind": "local", "name": self.name, "ok": True, "problems": [],
                "docker_ok": False, "compose_ok": False, "ram_mb": 0, "cores": 0,
                "os": "", "user": "", "docker_version": "", "compose_version": ""}
        if shutil.which("docker") is None:
            info["problems"].append("Docker is not installed here.")
            info["ok"] = False
            return info
        info["os"] = os.uname().sysname + " " + os.uname().release if hasattr(os, "uname") \
            else "Windows"
        info["cores"] = os.cpu_count() or 0
        version = self.docker(["--version"], timeout=20)
        info["docker_version"] = stdout_of(version)
        compose = self.docker(["compose", "version", "--short"], timeout=30)
        info["compose_ok"] = compose.returncode == 0
        info["compose_version"] = stdout_of(compose)
        info["docker_ok"] = self.alive()
        if not info["docker_ok"]:
            info["problems"].append("Docker is installed but not running here.")
        if not info["compose_ok"]:
            info["problems"].append("docker compose is missing on this computer.")
        mem = self._total_ram_mb()
        if mem:
            info["ram_mb"] = mem
        info["user"] = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        if not info["docker_ok"] or not info["compose_ok"]:
            info["ok"] = False
        return info

    @staticmethod
    def _total_ram_mb():
        try:
            with open("/proc/meminfo") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) // 1024
        except (OSError, ValueError, IndexError):
            pass
        try:
            out = execute(["wmic", "ComputerSystem", "get", "TotalPhysicalMemory", "/VALUE"],
                          timeout=20)
            for line in stdout_of(out).splitlines():
                if "=" in line:
                    return int(line.split("=", 1)[1].strip()) // (1024 * 1024)
        except (ValueError, OSError):
            pass
        return 0

    def open_tunnel(self, remote_ports, slot=0):
        """Nothing to forward: the node ports are already reachable here."""
        return {int(port): int(port) for port in remote_ports}

    def forwarded(self, remote_port):
        return int(remote_port)

    def tunnel_alive(self):
        return True

    def close_tunnel(self):
        return None

    def status_rpc_port(self, rpc_port, slot=0):
        return int(rpc_port)

    def public_ip(self):
        """This computer's address is already what the window shows."""
        return None


class SSHTransport:
    """Docker on a Linux server, driven with an SSH key."""

    kind = "ssh"
    ps_timeout = 25

    def __init__(self, name, host, user, port=22, key_path=None, remote_dir="~/xeqm",
                 color=None):
        self.name = name or host
        self.host = host
        self.user = user
        self.port = int(port or 22)
        self.key_path = str(key_path) if key_path else None
        self.remote_dir = str(remote_dir or "~/xeqm")
        self.color = colors.normal(color)
        self._tunnel = None
        self._tunnel_map = {}
        self._home = None

    @property
    def label(self):
        return self.user + "@" + self.host

    @property
    def short(self):
        return self.name

    @property
    def identity(self):
        return self.user + "@" + self.host

    def describe(self):
        return self.short + " (" + self.host + ")"

    def work_dir(self, local_path=None):
        """The folder on the server where this app's files live."""
        return self.resolve_dir()

    def resolve_dir(self):
        """The project folder as an absolute remote path (docker needs no ~ here)."""
        text = self.remote_dir.strip()
        if not text.startswith("~"):
            return text.rstrip("/") or "/"
        if self._home is None:
            result = self.shell("pwd", timeout=20)
            home = (result.stdout or "").strip() if result.returncode == 0 else ""
            self._home = home if home.startswith("/") else "/home/" + self.user
        rest = text[1:].lstrip("/")
        return (self._home.rstrip("/") + ("/" + rest if rest else "")).rstrip("/") or "/"

    def mirror_name(self):
        """Filesystem-safe name used for the local notes about this server."""
        safe = "".join(char if (char.isalnum() or char in "-_") else "-" for char in self.name)
        return (safe or "server").strip("-")[:40]

    def to_config(self):
        return {"kind": "ssh", "name": self.name, "host": self.host, "user": self.user,
                "port": self.port, "key_path": self.key_path or "",
                "remote_dir": self.remote_dir, "color": self.color}

    @staticmethod
    def remote_quote(path):
        """Quote a remote path but keep a leading ~ for the remote shell."""
        text = str(path)
        if text == "~":
            return "~"
        if text.startswith("~/"):
            return "~/" + shlex.quote(text[2:])
        return shlex.quote(text)

    def _ssh_base(self):
        ssh = shutil.which("ssh")
        if not ssh and os.name == "nt":
            candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                     "System32", "OpenSSH", "ssh.exe")
            if os.path.exists(candidate):
                ssh = candidate
        cmd = [ssh or "ssh", "-o", "BatchMode=yes",
               "-o", "ConnectTimeout=" + str(SSH_CONNECT_TIMEOUT),
               "-o", "StrictHostKeyChecking=accept-new",
               "-o", "ServerAliveInterval=30",
               "-p", str(self.port)]
        if self.key_path:
            cmd += ["-i", self.key_path]
        return cmd

    def shell(self, command_string, timeout=60):
        return self.run(self._ssh_base() + [self.identity, command_string], timeout=timeout)

    def run(self, argv, timeout=60, background=False):
        return execute(argv, timeout=timeout, background=background)

    def remote_command(self, argv):
        return " ".join(shlex.quote(str(part)) for part in argv)

    def docker(self, args, timeout=60, cwd=None):
        text = "docker " + " ".join(shlex.quote(str(part)) for part in args)
        if cwd:
            text = "cd " + self.remote_quote(cwd) + " && " + text
        return self.shell(text, timeout=timeout)

    def host_command(self, argv, tty=False):
        cmd = self._ssh_base()
        if tty:
            cmd += ["-t"]
        return cmd + [self.identity, self.remote_command(argv)]

    def upload(self, local_path, remote_path):
        cmd = ["scp", "-o", "BatchMode=yes",
               "-o", "ConnectTimeout=" + str(SSH_CONNECT_TIMEOUT),
               "-o", "StrictHostKeyChecking=accept-new",
               "-P", str(self.port)]
        if self.key_path:
            cmd += ["-i", self.key_path]
        target = str(remote_path)
        if target.startswith("~/"):
            target = target[2:]
        cmd += [str(local_path), self.identity + ":" + target]
        return self.run(cmd, timeout=180)

    def write_text(self, text, remote_path):
        handle = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                             encoding="utf-8", newline="\n")
        try:
            handle.write(unix_endings(text))
        finally:
            handle.close()
        try:
            target = str(remote_path)
            if "/" in target.lstrip("~"):
                parent = target.rsplit("/", 1)[0]
                if parent and parent != "~":
                    self.shell("mkdir -p " + self.remote_quote(parent), timeout=60)
            result = self.upload(handle.name, remote_path)
            if result.returncode != 0:
                raise RuntimeError(stderr_of(result) or "could not upload " + str(remote_path))
            return remote_path
        finally:
            try:
                os.unlink(handle.name)
            except OSError:
                pass

    def mkdir(self, path):
        return self.shell("mkdir -p " + self.remote_quote(path), timeout=60)

    def uid_gid(self):
        result = self.shell("id -u && id -g", timeout=20)
        lines = stdout_of(result).split()
        if result.returncode != 0 or len(lines) < 2:
            return None
        try:
            return (int(lines[0]), int(lines[1]))
        except ValueError:
            return None

    def prepare_dir(self, path, uid_gid=None):
        made = self.shell("mkdir -p " + self.remote_quote(path), timeout=60)
        if made.returncode != 0:
            return (False, stderr_of(made) or "could not create " + str(path))
        if not uid_gid:
            return (True, "")
        uid, gid = uid_gid
        owner = str(uid) + ":" + str(gid)
        change = self.shell("chown " + owner + " " + self.remote_quote(path), timeout=60)
        if change.returncode == 0:
            return (True, "")
        sudo = self.shell("sudo -n chown " + owner + " " + self.remote_quote(path), timeout=60)
        if sudo.returncode == 0:
            return (True, "")
        return (True, "Created " + str(path) + " but could not change its owner there. "
                      + (stderr_of(sudo) or stderr_of(change)))

    def key_ok(self):
        if not self.key_path:
            return (True, "")
        if not os.path.exists(self.key_path):
            return (False, "Private key not found: " + self.key_path)
        return (True, "")

    def alive(self):
        return self.shell("true", timeout=20).returncode == 0

    def probe(self):
        """One round trip that tells whether the server can run the nodes."""
        script = ("echo OS=$(uname -s) $(uname -m); "
                  "echo DOCKER=$(docker --version 2>&1 | head -1); "
                  "DAEMON_VER=$(docker info --format '{{.ServerVersion}}' 2>/dev/null); "
                  "if [ $? -eq 0 ]; then echo DAEMON=$DAEMON_VER; "
                  "else echo DAEMON_ERROR=$(docker info 2>&1 | head -1); fi; "
                  "echo COMPOSE=$(docker compose version --short 2>&1 | head -1); "
                  "echo RAM=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null); "
                  "echo CORES=$(nproc 2>/dev/null); "
                  "echo USER=$(id -un); "
                  "echo UID=$(id -u); "
                  "echo GROUPS=$(id -nG); "
                  "echo SUDO=$(sudo -n true 2>/dev/null && echo yes || echo no); "
                  "echo HOME=$(pwd)")
        result = self.shell(script, timeout=40)
        info = {"kind": "ssh", "name": self.name, "host": self.host, "ok": True,
                "problems": [], "docker_ok": False, "daemon_ok": False, "uid": -1,
                "compose_ok": False, "ram_mb": 0,
                "cores": 0, "os": "", "user": "", "groups": "", "sudo": False,
                "home": "", "docker_version": "", "daemon_error": "", "compose_version": ""}
        if result.returncode != 0:
            reason = stderr_of(result) or "no answer from " + self.identity
            info["problems"].append("Cannot open SSH to " + self.identity + ": " + reason)
            info["ok"] = False
            return info
        for line in stdout_of(result).splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if key == "OS":
                info["os"] = value
            elif key == "DOCKER":
                info["docker_version"] = value
            elif key == "DAEMON":
                info["daemon_ok"] = True
            elif key == "DAEMON_ERROR":
                info["daemon_error"] = value
            elif key == "COMPOSE":
                info["compose_version"] = value
                info["compose_ok"] = (value[:1].isdigit() or "v2" in value.lower()
                                      or ("version" in value.lower() and "v1" not in value.lower()))
            elif key == "RAM":
                info["ram_mb"] = int(value) if value.isdigit() else 0
            elif key == "CORES":
                info["cores"] = int(value) if value.isdigit() else 0
            elif key == "USER":
                info["user"] = value
            elif key == "UID":
                info["uid"] = int(value) if value.isdigit() else -1
            elif key == "GROUPS":
                info["groups"] = value
            elif key == "SUDO":
                info["sudo"] = value == "yes"
            elif key == "HOME":
                info["home"] = value
        info["docker_ok"] = info["daemon_ok"]
        if not info["daemon_ok"]:
            reason = info["daemon_error"] or info["docker_version"] or "no answer"
            installed = info["docker_version"].lower().startswith("docker version")
            problem = "Docker is not working on " + self.host + " (" + reason + ")"
            low = reason.lower()
            if installed and "permission denied" in low:
                problem += (". Fix: sudo usermod -aG docker " + (info["user"] or self.user)
                            + " (then log out and in again)")
            elif installed and ("cannot connect" in low or "daemon running" in low):
                problem += ". The docker service seems stopped. " \
                           "Fix: sudo systemctl start docker"
            elif not installed:
                problem += ". Docker itself does not look installed there."
            info["problems"].append(problem)
        elif info["uid"] != 0 and "docker" not in info["groups"].split():
            problem = ("User " + (info["user"] or self.user) + " is not in the docker group on "
                       + self.host + ". Fix: sudo usermod -aG docker "
                       + (info["user"] or self.user) + " (then log out and in again)")
            if info["sudo"]:
                problem += " — your sudo works, but the nodes need plain docker to keep running unattended"
            info["problems"].append(problem)
        if not info["compose_ok"]:
            info["problems"].append("docker compose v2 is missing on " + self.host)
        if info["os"] and "Linux" not in info["os"]:
            info["problems"].append("The nodes are built for Linux, this server reports "
                                    + info["os"])
        if not info["ok"] or info["problems"]:
            info["ok"] = not info["problems"]
        return info

    @staticmethod
    def forward_port(slot, index, base=FORWARD_BASE):
        return int(base) + int(slot) * FORWARD_SLOTS + int(index)

    def open_tunnel(self, remote_ports, slot=0):
        """Forwards 127.0.0.1:<port> on the server to a free local port."""
        ports = sorted({int(port) for port in remote_ports})
        if not ports:
            self.close_tunnel()
            return {}
        if (self._tunnel is not None and self._tunnel.poll() is None
                and self._tunnel_map and set(self._tunnel_map) == set(ports)):
            return dict(self._tunnel_map)
        self.close_tunnel()
        mapping = {}
        args = self._ssh_base() + ["-N"]
        for index, remote_port in enumerate(ports):
            local_port = self.forward_port(slot, index)
            mapping[remote_port] = local_port
            args += ["-L", "127.0.0.1:" + str(local_port) + ":127.0.0.1:" + str(remote_port)]
        args.append(self.identity)
        try:
            self._tunnel = self.run(args, background=True)
        except OSError:
            self._tunnel_map = {}
            return {}
        self._tunnel_map = mapping
        time.sleep(0.6)
        return dict(mapping)

    def forwarded(self, remote_port):
        return self._tunnel_map.get(int(remote_port))

    def tunnel_alive(self):
        return self._tunnel is not None and self._tunnel.poll() is None

    def close_tunnel(self):
        tunnel = self._tunnel
        self._tunnel = None
        self._tunnel_map = {}
        if tunnel is None:
            return
        try:
            if tunnel.poll() is None:
                tunnel.terminate()
        except OSError:
            pass

    def status_rpc_port(self, rpc_port, slot=0):
        """Where to ask for the RPC of a node that runs over there."""
        return self.forwarded(rpc_port) or self.open_tunnel([rpc_port], slot=slot).get(int(rpc_port))

    def public_ip(self):
        """The address other computers can reach this server at, seen from itself."""
        for url in PUBLIC_IP_URLS:
            try:
                result = self.shell("curl -fsS -4 --max-time 6 '" + url + "'", timeout=20)
            except OSError:
                continue
            for line in stdout_of(result).splitlines():
                candidate = line.strip()
                if looks_like_ipv4(candidate):
                    return candidate
        if looks_like_ipv4(self.host):
            return str(self.host).strip()
        return None
