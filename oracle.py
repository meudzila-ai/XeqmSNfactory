"""EXIOM Oracle sidecar lifecycle for local Docker and SSH targets.

The sidecar is added to the same compose project as its service node.  This is
important: it shares the node's network namespace and can use the node admin RPC
without publishing another port.  Key and passphrase files are never printed or
written into the compose file.
"""

import base64
import json
import os
import re
import secrets
import subprocess
import urllib.request

from docker_mgr import DockerManager
from network import Network


class ExiomOracle:
    SERVICE = "exiom-oracle"
    IMAGE = "ghcr.io/xeqmlabs/exiom-oracle-sidecar:latest"
    CONFIG_PATH = "/etc/exiom-oracle/config.toml"
    NODE_RE = re.compile(r"^sn\d{2,}$")

    @staticmethod
    def _text(value):
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        return str(value or "")

    @classmethod
    def _remote(cls, transport):
        return getattr(transport, "kind", "local") != "local"

    @classmethod
    def _base(cls, transport, local_base=None):
        if cls._remote(transport):
            base = transport.work_dir()
        else:
            if not local_base:
                raise ValueError("Choose a deployment folder for the local node.")
            base = os.path.abspath(os.path.expandvars(os.path.expanduser(str(local_base))))
        if not base:
            raise ValueError("The Docker working folder is not available.")
        return str(base)

    @classmethod
    def _path(cls, base, remote, *parts):
        if remote:
            return base.rstrip("/") + "/" + "/".join(parts)
        return os.path.join(base, *parts)

    @classmethod
    def _exists(cls, transport, path, directory=False):
        """Check a file without accidentally treating a permission error as absence."""
        remote = cls._remote(transport)
        if remote:
            test = "test -d" if directory else "test -f"
            quoted = transport.remote_quote(path)
            result = transport.shell(test + " " + quoted, timeout=30)
            if getattr(result, "returncode", 1) == 0:
                return True
            # The container user owns the oracle directory after setup.  A
            # passwordless sudo fallback keeps later status/init checks usable.
            result = transport.shell("sudo -n " + test + " " + quoted, timeout=30)
            return getattr(result, "returncode", 1) == 0
        try:
            return os.path.isdir(path) if directory else os.path.isfile(path)
        except OSError:
            pass
        if os.name != "nt":
            try:
                test = "-d" if directory else "-f"
                result = subprocess.run(
                    ["sudo", "-n", "test", test, path],
                    capture_output=True, text=True, timeout=30,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return result.returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
        return False

    @classmethod
    def _mkdir(cls, transport, path):
        if cls._remote(transport):
            result = transport.mkdir(path)
            if getattr(result, "returncode", 1) != 0:
                raise RuntimeError(cls._text(getattr(result, "stderr", "")) or
                                   "Could not create " + path)
        else:
            os.makedirs(path, exist_ok=True)

    @classmethod
    def _write(cls, transport, path, text):
        transport.write_text(text, path)

    @classmethod
    def _docker_os(cls, transport):
        result = transport.docker(["info", "--format", "{{.OSType}}"], timeout=30)
        if getattr(result, "returncode", 1) != 0:
            raise RuntimeError("Docker is not available on this target.")
        os_type = cls._text(getattr(result, "stdout", "")).strip().lower()
        if os_type != "linux":
            raise RuntimeError(
                "EXIOM Oracle needs Linux containers (Docker Desktop on Windows, "
                "or Linux Docker on a server); this target reports " +
                (os_type or "an unknown container OS") + "."
            )

    @classmethod
    def _node_running(cls, transport, node_name):
        result = transport.docker(
            ["inspect", "--format", "{{.State.Running}}", node_name], timeout=30
        )
        return (getattr(result, "returncode", 1) == 0 and
                cls._text(getattr(result, "stdout", "")).strip().lower() == "true")

    @classmethod
    def _node_problem(cls, transport, node_name):
        """Return a human-readable reason why enrollment is not safe yet."""
        if not cls._node_running(transport, node_name):
            return "The node container is not running. Start it before enrollment."
        port = 9231 + (int(node_name[2:]) - 1) * 10
        if cls._remote(transport):
            info = Network.rpc_call_through(transport, port, "get_info")
        else:
            info = Network.rpc_call(port, "get_info")
        if not isinstance(info, dict) or info.get("error"):
            reason = info.get("error", "no RPC answer") if isinstance(info, dict) else info
            return "The node admin RPC is not answering: " + str(reason)
        status_line = str(info.get("status_line", "") or "")
        if not status_line:
            return "The node RPC did not return a status_line; SN: active cannot be confirmed."
        if "SN: active" not in status_line:
            return "The node is not SN: active yet; wait for registration and staking."
        try:
            height = int(info.get("height", 0) or 0)
            target = int(info.get("target_height", 0) or 0)
            if target > 0 and height < target:
                return "The node is still syncing; wait until it is fully synced."
        except (TypeError, ValueError):
            pass
        return ""

    @classmethod
    def _compose(cls, transport, base, args, timeout=300):
        return transport.docker(
            ["compose", "-f", "docker-compose.yml"] + list(args),
            cwd=base, timeout=timeout,
        )

    @classmethod
    def _attachment_ok(cls, transport, base, node_name, say):
        """Do not operate another node's sidecar through a stale UI selection."""
        attached = DockerManager.attached_oracle_node(base, transport=transport)
        if attached and attached != node_name:
            say("❌ EXIOM Oracle: this compose project belongs to " + attached +
                "; select that node instead.")
            return False
        return True

    @classmethod
    def _failure(cls, result):
        text = (cls._text(getattr(result, "stderr", "")) + "\n" +
                cls._text(getattr(result, "stdout", ""))).strip()
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            return lines[-1]
        return "exit code " + str(getattr(result, "returncode", "?"))

    @classmethod
    def _config_text(cls, port):
        # This is the public mainnet layout from config/config.toml.example.
        # --init creates config.key.enc beside this file; --enroll adds its token
        # to [platform].  Existing files are deliberately never overwritten.
        return """# EXIOM Oracle mainnet configuration
[identity]
key_file = "/etc/exiom-oracle/config.key.enc"

[daemon]
rpc_url = "http://127.0.0.1:%d"

[platform]
api_url = "https://api.exiom.network"

[chain]
gate_address = "0x2e1A26a55cB53AB4bA6d097f9f69de61E1efFA84"
chain_id = 4663

[duty]
poll_interval = 60
mask_quorum = 1

[[mask_source]]
name = "vellitas"
url = "https://exiom.vellitas.com/v1/mask/current"
pubkey = "4dddf386a545ee35b531325bb51f09bc5a33862c36a713d14dc337ab618a14da"

[relay]
rh_rpc_url = ""
""" % port

    @classmethod
    def _own_files(cls, transport, oracle_dir, secret_file):
        """Set mount ownership through a one-off shell in the published image.

        This avoids host-specific chown/sudo behavior: the same Docker command
        works in Docker Desktop on Windows and in Linux Docker/SSH targets.
        The entrypoint is overridden, so the oracle itself is not started here.
        """
        if cls._remote(transport):
            host_dir = oracle_dir
            host_secret = secret_file
        else:
            host_dir = os.path.abspath(oracle_dir).replace("\\", "/")
            host_secret = os.path.abspath(secret_file).replace("\\", "/")
        command = (
            "chown -R 10001:10001 /oracle /secret && "
            "chmod 755 /oracle && chmod 600 /secret /oracle/config.toml && "
            "if [ -f /oracle/config.key.enc ]; then chmod 600 /oracle/config.key.enc; fi"
        )
        try:
            result = transport.docker([
                "run", "--rm", "--network", "none", "--user", "0",
                "--entrypoint", "/bin/sh",
                "-v", host_dir + ":/oracle",
                "-v", host_secret + ":/secret",
                DockerManager.ORACLE_IMAGE,
                "-c", command,
            ], timeout=600)
        except Exception as exc:
            return False, "Docker could not prepare oracle file ownership: " + str(exc)
        if getattr(result, "returncode", 1) != 0:
            error = cls._text(getattr(result, "stderr", "")).strip()
            return False, ("Docker could not set uid/gid 10001 on the oracle files" +
                           (": " + error if error else ""))
        return True, ""

    @classmethod
    def prepare(cls, transport, node_name, local_base=None, log=None):
        """Write public config and a new passphrase, then attach the compose service."""
        say = log or (lambda message: print(message))
        try:
            if not cls.NODE_RE.match(str(node_name or "")):
                say("❌ EXIOM Oracle: invalid node name.")
                return False
            base = cls._base(transport, local_base)
            remote = cls._remote(transport)
            cls._docker_os(transport)
            if not DockerManager.compose_has_service(base, node_name, transport=transport):
                say("❌ EXIOM Oracle: deploy " + node_name + " first; its compose service is missing.")
                return False
            attached = DockerManager.attached_oracle_node(base, transport=transport)
            if attached and attached != node_name:
                say("❌ EXIOM Oracle: this compose project is already attached to " + attached +
                    ". Remove that sidecar before choosing another node.")
                return False

            oracle_dir = cls._path(base, remote, "oracle", node_name)
            secret_dir = cls._path(base, remote, "oracle", "secrets")
            config_file = cls._path(base, remote, "oracle", node_name, "config.toml")
            key_file = cls._path(base, remote, "oracle", node_name, "config.key.enc")
            secret_file = cls._path(base, remote, "oracle", "secrets", node_name + "_passphrase")
            cls._mkdir(transport, oracle_dir)
            cls._mkdir(transport, secret_dir)

            key_exists = cls._exists(transport, key_file)
            secret_exists = cls._exists(transport, secret_file)
            if key_exists and not secret_exists:
                say("❌ EXIOM Oracle: the key exists but its passphrase file is missing. "
                    "Restore the backup; do not generate a new key.")
                return False
            if not cls._exists(transport, config_file):
                port = 9231 + (int(node_name[2:]) - 1) * 10
                cls._write(transport, config_file, cls._config_text(port))
            if not secret_exists:
                passphrase = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
                cls._write(transport, secret_file, passphrase)

            ok, note = cls._own_files(transport, oracle_dir, secret_file)
            if not ok:
                say("❌ EXIOM Oracle: " + note)
                return False
            if not DockerManager.add_oracle_service(base, node_name, transport=transport):
                say("❌ EXIOM Oracle: could not add the sidecar to docker-compose.yml.")
                return False
            check = transport.docker(
                ["compose", "-f", "docker-compose.yml", "config"],
                cwd=base, timeout=60,
            )
            if getattr(check, "returncode", 1) != 0:
                say("❌ EXIOM Oracle: compose validation failed: " + cls._failure(check))
                return False
            say("✅ EXIOM Oracle files prepared for " + node_name +
                ". Run ORACLE INIT once to create the key.")
            return True
        except Exception as exc:
            say("❌ EXIOM Oracle setup failed: " + str(exc))
            return False

    @classmethod
    def init(cls, transport, node_name, local_base=None, log=None):
        say = log or (lambda message: print(message))
        if not cls.prepare(transport, node_name, local_base, say):
            return False
        try:
            base = cls._base(transport, local_base)
            remote = cls._remote(transport)
            key_file = cls._path(base, remote, "oracle", node_name, "config.key.enc")
            if cls._exists(transport, key_file):
                say("ℹ️ EXIOM Oracle: " + node_name + " already has a key; INIT was skipped.")
                return True
            if not cls._node_running(transport, node_name):
                say("❌ EXIOM Oracle: start " + node_name + " before running INIT.")
                return False
            result = cls._compose(
                transport, base,
                ["run", "--rm", cls.SERVICE, "--init", "--config", cls.CONFIG_PATH],
                timeout=300,
            )
            if getattr(result, "returncode", 1) != 0:
                say("❌ EXIOM Oracle INIT failed: " + cls._failure(result))
                return False
            say("✅ EXIOM Oracle key created for " + node_name +
                ". Back up config.key.enc and the passphrase file offline; never run INIT again.")
            return True
        except Exception as exc:
            say("❌ EXIOM Oracle INIT failed: " + str(exc))
            return False

    @classmethod
    def enroll(cls, transport, node_name, local_base=None, log=None):
        say = log or (lambda message: print(message))
        try:
            base = cls._base(transport, local_base)
            remote = cls._remote(transport)
            config_file = cls._path(base, remote, "oracle", node_name, "config.toml")
            key_file = cls._path(base, remote, "oracle", node_name, "config.key.enc")
            if not cls._attachment_ok(transport, base, node_name, say):
                return False
            if not cls._exists(transport, config_file) or not cls._exists(transport, key_file):
                say("❌ EXIOM Oracle: run ORACLE INIT first; no key/config was found.")
                return False
            problem = cls._node_problem(transport, node_name)
            if problem:
                say("❌ EXIOM Oracle ENROLL: " + problem)
                return False
            result = cls._compose(
                transport, base,
                ["run", "--rm", cls.SERVICE, "--enroll", "--config", cls.CONFIG_PATH],
                timeout=300,
            )
            if getattr(result, "returncode", 1) != 0:
                say("❌ EXIOM Oracle ENROLL failed: " + cls._failure(result))
                return False
            say("✅ EXIOM Oracle enrollment command finished for " + node_name +
                ". Start it, then wait for the separate on-chain committee admission.")
            return True
        except Exception as exc:
            say("❌ EXIOM Oracle ENROLL failed: " + str(exc))
            return False

    @classmethod
    def start(cls, transport, node_name, local_base=None, log=None):
        say = log or (lambda message: print(message))
        try:
            base = cls._base(transport, local_base)
            remote = cls._remote(transport)
            config_file = cls._path(base, remote, "oracle", node_name, "config.toml")
            key_file = cls._path(base, remote, "oracle", node_name, "config.key.enc")
            if not cls._attachment_ok(transport, base, node_name, say):
                return False
            if not cls._exists(transport, config_file) or not cls._exists(transport, key_file):
                say("❌ EXIOM Oracle: run ORACLE INIT first.")
                return False
            if not cls._node_running(transport, node_name):
                say("❌ EXIOM Oracle: the node container is not running.")
                return False
            result = cls._compose(transport, base, ["up", "-d", cls.SERVICE], timeout=300)
            if getattr(result, "returncode", 1) != 0:
                say("❌ EXIOM Oracle START failed: " + cls._failure(result))
                return False
            say("✅ EXIOM Oracle start requested for " + node_name +
                ". If the log says 'not enrolled', run ORACLE ENROLL first.")
            return True
        except Exception as exc:
            say("❌ EXIOM Oracle START failed: " + str(exc))
            return False

    @classmethod
    def stop(cls, transport, node_name, local_base=None, log=None):
        say = log or (lambda message: print(message))
        try:
            base = cls._base(transport, local_base)
            if not cls._attachment_ok(transport, base, node_name, say):
                return False
            if not DockerManager.compose_has_service(base, cls.SERVICE, transport=transport):
                say("ℹ️ EXIOM Oracle is not configured on this target.")
                return True
            result = cls._compose(transport, base, ["stop", cls.SERVICE], timeout=120)
            if getattr(result, "returncode", 1) != 0:
                say("❌ EXIOM Oracle STOP failed: " + cls._failure(result))
                return False
            say("✅ EXIOM Oracle sidecar stopped; the service node was not stopped.")
            return True
        except Exception as exc:
            say("❌ EXIOM Oracle STOP failed: " + str(exc))
            return False

    @classmethod
    def remove(cls, transport, node_name, local_base=None, log=None):
        """Stop and detach the sidecar, but never delete its key or passphrase."""
        say = log or (lambda message: print(message))
        try:
            base = cls._base(transport, local_base)
            if not cls._attachment_ok(transport, base, node_name, say):
                return False
            if not DockerManager.compose_has_service(base, cls.SERVICE, transport=transport):
                say("ℹ️ EXIOM Oracle is not configured on this target.")
                return True
            result = cls._compose(transport, base, ["stop", cls.SERVICE], timeout=120)
            if getattr(result, "returncode", 1) != 0:
                say("❌ EXIOM Oracle REMOVE could not stop the sidecar: " + cls._failure(result))
                return False
            if not DockerManager.remove_oracle_service(base, transport=transport):
                say("❌ EXIOM Oracle REMOVE could not update docker-compose.yml.")
                return False
            say("✅ EXIOM Oracle sidecar removed from compose. Key and passphrase files were kept.")
            return True
        except Exception as exc:
            say("❌ EXIOM Oracle REMOVE failed: " + str(exc))
            return False

    @classmethod
    def _platform_status(cls, say):
        """Read public platform health; never print keys or the member roster."""
        endpoints = (
            ("config", "https://api.exiom.network/v1/oracle/config"),
            ("gate/members", "https://api.exiom.network/v1/oracle/gate/members"),
            ("readiness", "https://api.exiom.network/v1/oracle/readiness"),
        )
        for name, url in endpoints:
            try:
                request = urllib.request.Request(
                    url, headers={"Accept": "application/json",
                                  "User-Agent": "XeqM-SN-Factory"})
                with urllib.request.urlopen(request, timeout=10) as response:
                    body = response.read(2 * 1024 * 1024)
                    say("🌐 EXIOM platform " + name + ": HTTP " +
                        str(getattr(response, "status", "?")))
                    try:
                        data = json.loads(body)
                    except (ValueError, UnicodeDecodeError):
                        say("   Response was not complete JSON; no roster was printed.")
                        continue
                    if not isinstance(data, dict):
                        continue
                    if name == "config":
                        say("   members=%s threshold=%s chain_id=%s" % (
                            data.get("member_count", "?"),
                            data.get("threshold", "?"),
                            data.get("chain_id", "?")))
                    elif name == "gate/members":
                        say("   registered=%s enrolled=%s threshold=%s "
                            "in_sync=%s gate_sealed=%s" % (
                                data.get("registered", "?"),
                                data.get("enrolled", "?"),
                                data.get("threshold", "?"),
                                data.get("in_sync", "?"),
                                data.get("gate_sealed", "?")))
                    else:
                        say("   ready=%s" % data.get("ready", "?"))
                        problems = []
                        for group in ("checks", "types"):
                            for item in data.get(group, []) or []:
                                if not isinstance(item, dict):
                                    continue
                                item_status = item.get("status")
                                configured = item.get("configured")
                                if (item_status not in (None, "ok", "idle")
                                        or configured is False):
                                    label = str(item.get("name", "unknown"))
                                    detail = item_status or (
                                        "not configured" if configured is False else "")
                                    problems.append(label +
                                                    (":" + str(detail) if detail else ""))
                        if problems:
                            say("   attention: " + ", ".join(problems[:8]))
            except Exception as exc:
                say("⚠️ EXIOM platform " + name + " unavailable: " + str(exc))

    @classmethod
    def status(cls, transport, node_name, local_base=None, log=None):
        say = log or (lambda message: print(message))
        try:
            base = cls._base(transport, local_base)
            if not cls._attachment_ok(transport, base, node_name, say):
                return False
            if not DockerManager.compose_has_service(base, cls.SERVICE, transport=transport):
                say("ℹ️ EXIOM Oracle is not configured on this target.")
                return False
            say("⏳ EXIOM Oracle status for " + node_name + " on " + transport.describe() + " ...")
            ps = cls._compose(transport, base, ["ps", cls.SERVICE], timeout=60)
            if getattr(ps, "returncode", 1) == 0:
                output = cls._text(getattr(ps, "stdout", "")).strip()
                if output:
                    say(output)
            logs = cls._compose(
                transport, base, ["logs", "--tail", "30", cls.SERVICE], timeout=60
            )
            if getattr(logs, "returncode", 1) == 0:
                output = cls._text(getattr(logs, "stdout", "")).strip()
                if output:
                    say(output)
            problem = cls._node_problem(transport, node_name)
            if problem:
                say("⚠️ Node check: " + problem)
            cls._platform_status(say)
            return getattr(ps, "returncode", 1) == 0
        except Exception as exc:
            say("❌ EXIOM Oracle STATUS failed: " + str(exc))
            return False

    @classmethod
    def run(cls, transport, node_name, action, local_base=None, log=None):
        actions = {
            "init": cls.init,
            "enroll": cls.enroll,
            "start": cls.start,
            "stop": cls.stop,
            "remove": cls.remove,
            "status": cls.status,
        }
        if action not in actions:
            return False
        return actions[action](transport, node_name, local_base=local_base, log=log)
