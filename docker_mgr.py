import json
import re
import shutil
import subprocess
import os
import time
import yaml
import psutil   # type: ignore

class DockerManager:
    IMAGE = "ghcr.io/xeqmlabs/xeqm-node:latest"
    ORACLE_SERVICE = "exiom-oracle"
    ORACLE_IMAGE = "ghcr.io/xeqmlabs/exiom-oracle-sidecar:latest"
    ORACLE_SECRET = "exiom_oracle_passphrase"

    STATE_FILE = ".deployed_nodes.json"
    NODE_RE = re.compile(r"^sn\d{2,}$")

    UP_TIMEOUT = 600
    PULL_TIMEOUT = 900
    DOWN_TIMEOUT = 120

    @staticmethod
    def _get_creationflags():
        """Returns CREATE_NO_WINDOW flag only if running on Windows OS."""
        if os.name == 'nt':
            return getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        return 0

    @staticmethod
    def _is_posix():
        """True on Linux/macOS."""
        return os.name != "nt"

    @staticmethod
    def state_path(base_path):
        return os.path.join(base_path, DockerManager.STATE_FILE)

    @staticmethod
    def load_deployed(base_path, fallback_names=None):
        """Node names already deployed from this folder."""
        def adopt_fallback():
            if not fallback_names:
                return set()
            return {n for n in fallback_names if DockerManager.NODE_RE.match(str(n))}

        try:
            with open(DockerManager.state_path(base_path), "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return adopt_fallback()
        except (OSError, ValueError) as e:
            print(f"⚠️ Could not read deployment state, falling back to running containers: {e}")
            return adopt_fallback()

        if not isinstance(data, list):
            return adopt_fallback()
        return {str(n) for n in data if DockerManager.NODE_RE.match(str(n))}

    @staticmethod
    def record_deployed(base_path, names):
        """Merge node names into the state file (written atomically)."""
        merged = sorted(DockerManager.load_deployed(base_path) | set(names))
        target = DockerManager.state_path(base_path)
        tmp = target + ".tmp"
        try:
            folder = os.path.dirname(target)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(merged, f)
            os.replace(tmp, target)
        except OSError as e:
            print(f"⚠️ Could not save deployment state: {e}")
        return merged

    @staticmethod
    def names_from_indices(indices):
        return [f"sn{i + 1:02d}" for i in indices]

    @staticmethod
    def indices_from_names(names):
        out = []
        for n in names:
            n = str(n)
            if DockerManager.NODE_RE.match(n):
                out.append(int(n[2:]) - 1)
        return sorted(i for i in out if i >= 0)

    @staticmethod
    def running_deselected(tracked_names, selected_indices, running_names):
        """Containers that are up but not part of this deploy."""
        selected = set(DockerManager.names_from_indices(selected_indices))
        running = set(running_names or ())
        return sorted(n for n in (set(tracked_names) - selected) if n in running)

    @staticmethod
    def container_uid_gid():
        """Numeric uid:gid the node image runs as, or None when not usable."""
        try:
            res = subprocess.run(
                ["docker", "image", "inspect", DockerManager.IMAGE,
                 "--format", "{{.Config.User}}"],
                capture_output=True, text=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=10
            )
            if res.returncode != 0:
                return None
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return None

        user = (res.stdout or "").strip().strip('"')
        if not user:
            return None
        parts = user.split(":")
        if not parts[0].isdigit():
            return None
        uid = int(parts[0])
        gid = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else uid
        if uid == 0:
            return None
        return uid, gid

    @staticmethod
    def prepare_data_dir(path, uid_gid=None):
        """Hand a bind-mounted data dir to the container user."""
        if not DockerManager._is_posix():
            return None
        if uid_gid is None:
            uid_gid = DockerManager.container_uid_gid()
        if not uid_gid:
            return None

        uid, gid = uid_gid
        if uid == 0:
            return None  # root already owns everything it needs
        try:
            os.chown(path, uid, gid)
            return None
        except PermissionError:
            return (f"⚠️ {path} cannot be given to the container user. Run: "
                    f"sudo chown -R {uid}:{gid} \"{path}\"")
        except (OSError, AttributeError) as e:
            return f"⚠️ Could not set ownership on {path}: {e}"

    CHAIN_COPY = ("lmdb", "sqlite.db", "sqlite.db-shm", "sqlite.db-wal",
                  "ons.db", "ons.db-shm", "ons.db-wal")

    MIN_SEED_BYTES = 200 * 1024 * 1024

    SEED_TIMEOUT = 1800
    SEED_STOP_GRACE = 30

    @staticmethod
    def _local_chain_bytes(data_dir):
        """How much chain one folder on this computer already holds."""
        total = 0
        for entry in DockerManager.CHAIN_COPY:
            path = os.path.join(data_dir, entry)
            try:
                if os.path.isfile(path):
                    total += os.path.getsize(path)
                elif os.path.isdir(path):
                    for root, _kept, files in os.walk(path):
                        for one in files:
                            try:
                                total += os.path.getsize(os.path.join(root, one))
                            except OSError:
                                pass
            except OSError:
                pass
        return total

    @staticmethod
    def chain_sizes(dirs, transport=None):
        """{folder: bytes of chain} for folders on one machine, in one question."""
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        if not dirs:
            return {}
        if not remote:
            return {one: DockerManager._local_chain_bytes(one) for one in dirs}
        script = ["for d in " + " ".join(transport.remote_quote(one) for one in dirs) + "; do",
                  "  n=0",
                  "  for f in " + " ".join(DockerManager.CHAIN_COPY) + "; do",
                  '    if [ -e "$d/$f" ]; then',
                  '      s=$(du -sb "$d/$f" 2>/dev/null | cut -f1)',
                  '      if [ -n "$s" ]; then n=$((n + s)); fi',
                  "    fi",
                  "  done",
                  '  echo "$d|$n"',
                  "done"]
        sizes = {}
        try:
            res = transport.shell("\n".join(script), timeout=180)
            for line in (getattr(res, "stdout", "") or "").splitlines():
                head, _, tail = line.rpartition("|")
                if head and tail.strip().isdigit():
                    sizes[head] = int(tail.strip())
        except Exception:
            return {}
        return sizes

    @staticmethod
    def _parse_node_dirs(text):
        """docker inspect output in, {node name: data folder} out."""
        found = {}
        for line in (text or "").splitlines():
            name, _, rest = line.partition("|")
            name = name.strip().lstrip("/")
            if not DockerManager.NODE_RE.match(name):
                continue
            for source in rest.split(";"):
                where = source.strip().rstrip("/\\")
                if where and DockerManager.NODE_RE.match(os.path.basename(where)):
                    found[name] = where
                    break
        return found

    @staticmethod
    def node_data_dirs(transport=None):
        """Every node folder this machine's Docker knows about, stopped ones"""
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        listing = ["ps", "-a", "--filter", "name=sn", "--format", "{{.ID}}"]
        shape = ["inspect", "--format", "{{.Name}}|{{range .Mounts}}{{.Source}};{{end}}"]
        try:
            if remote:
                listed = transport.docker(listing, timeout=transport.ps_timeout)
                ids = (getattr(listed, "stdout", "") or "").split()
                if not ids:
                    return {}
                seen = transport.docker(shape + ids, timeout=transport.ps_timeout)
            else:
                listed = subprocess.run(["docker"] + listing, capture_output=True, text=True,
                                        creationflags=DockerManager._get_creationflags(),
                                        timeout=15)
                ids = (listed.stdout or "").split()
                if not ids:
                    return {}
                seen = subprocess.run(["docker"] + shape + ids, capture_output=True, text=True,
                                      creationflags=DockerManager._get_creationflags(),
                                      timeout=20)
        except Exception:
            return {}
        return DockerManager._parse_node_dirs(getattr(seen, "stdout", ""))

    @staticmethod
    def _chain_running(name, transport=None):
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        ask = ["inspect", "-f", "{{.State.Running}}", name]
        try:
            if remote:
                res = transport.docker(ask, timeout=30)
            else:
                res = subprocess.run(["docker"] + ask, capture_output=True, text=True,
                                     creationflags=DockerManager._get_creationflags(),
                                     timeout=20)
            return (getattr(res, "stdout", "") or "").strip().lower() == "true"
        except Exception:
            return False

    @staticmethod
    def _pause(name, transport=None):
        """Stops a node so its database is not being written while it is read."""
        if not DockerManager._chain_running(name, transport):
            return False
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        stop = ["stop", "-t", str(DockerManager.SEED_STOP_GRACE), name]
        try:
            if remote:
                transport.docker(stop, timeout=DockerManager.SEED_STOP_GRACE + 60)
            else:
                subprocess.run(["docker"] + stop, capture_output=True, text=True,
                               creationflags=DockerManager._get_creationflags(),
                               timeout=DockerManager.SEED_STOP_GRACE + 60)
        except Exception:
            return False
        return not DockerManager._chain_running(name, transport)

    @staticmethod
    def _resume(name, transport=None):
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        try:
            if remote:
                transport.docker(["start", name], timeout=120)
            else:
                subprocess.run(["docker", "start", name], capture_output=True, text=True,
                               creationflags=DockerManager._get_creationflags(), timeout=120)
        except Exception:
            pass

    @staticmethod
    def _own_tree(path, uid_gid, transport=None):
        """The copied files belong to whoever ran the copy; the node that reads"""
        if not uid_gid:
            return
        owner = "%s:%s" % (uid_gid[0], uid_gid[1])
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        if remote:
            quoted = transport.remote_quote(path)
            try:
                transport.shell("chown -R " + owner + " " + quoted + " 2>/dev/null || "
                                "sudo -n chown -R " + owner + " " + quoted, timeout=300)
            except Exception:
                pass
            return
        if os.name == "nt":
            return
        uid, gid = uid_gid
        try:
            for root, kept, files in os.walk(path):
                for one in list(kept) + files:
                    try:
                        os.chown(os.path.join(root, one), uid, gid)
                    except OSError:
                        pass
            os.chown(path, uid, gid)
        except (OSError, TypeError, ValueError):
            pass

    @staticmethod
    def _copy_chain(source, target, transport=None, uid_gid=None):
        """Chain files only, from one node folder to another on the same machine."""
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        try:
            if remote:
                lines = ["mkdir -p " + transport.remote_quote(target)]
                for entry in DockerManager.CHAIN_COPY:
                    lines.append("if [ -e " + transport.remote_quote(source + "/" + entry)
                                 + " ]; then cp -a " + transport.remote_quote(source + "/" + entry)
                                 + " " + transport.remote_quote(target) + "/; fi")
                res = transport.shell("\n".join(lines),
                                      timeout=DockerManager.SEED_TIMEOUT)
                ok = getattr(res, "returncode", 1) == 0
            else:
                for entry in DockerManager.CHAIN_COPY:
                    here = os.path.join(source, entry)
                    if os.path.isdir(here):
                        shutil.copytree(here, os.path.join(target, entry), dirs_exist_ok=True)
                    elif os.path.isfile(here):
                        shutil.copy2(here, os.path.join(target, entry))
                ok = True
        except OSError:
            return False
        if ok:
            DockerManager._own_tree(target, uid_gid, transport)
        return ok

    @staticmethod
    def seed_new_nodes(new_names, base_path, transport=None, log=None):
        """Hands brand-new node folders the chain a node on that machine already has."""
        say = log or (lambda message: None)
        if not new_names:
            return []
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        if remote and not (hasattr(transport, "shell") and hasattr(transport, "remote_quote")):
            # Looking for a copy must never be the reason a deploy fails.
            say("⚠️ Cannot look for a chain to copy on " + transport.describe()
                + "; the new nodes will sync from the network.")
            return []

        def folder(name):
            if remote:
                return base_path.rstrip("/") + "/data/" + name
            return os.path.normpath(os.path.join(base_path, "data", name)).replace("\\", "/")

        known = DockerManager.node_data_dirs(transport)
        wanted = [folder(name) for name in new_names]
        sizes = DockerManager.chain_sizes(list(dict.fromkeys(list(known.values()) + wanted)),
                                         transport=transport)
        fresh = [name for name in new_names if not sizes.get(folder(name), 0)]
        if not fresh:
            return []

        best_name, best_dir, best_bytes = "", "", 0
        for name in sorted(known):
            where = known[name]
            if where in wanted:
                continue          # a node never copies onto itself
            if sizes.get(where, 0) > best_bytes:
                best_name, best_dir, best_bytes = name, where, sizes.get(where, 0)
        if best_bytes < DockerManager.MIN_SEED_BYTES:
            say("Nothing on this computer has a full chain to copy from yet, so "
                + ", ".join(fresh) + " will sync from the network.")
            return []

        gigabytes = best_bytes / (1024.0 ** 3)
        uid_gid = transport.uid_gid() if remote else DockerManager.container_uid_gid()
        say("⏳ " + best_name + " is paused while its " + f"{gigabytes:.1f} GB chain is copied"
            + " to " + ", ".join(fresh) + " ...")
        began = time.time()
        stopped = DockerManager._pause(best_name, transport)
        given = []
        try:
            for name in fresh:
                if DockerManager._copy_chain(best_dir, folder(name), transport, uid_gid):
                    given.append(name)
        finally:
            if stopped:
                DockerManager._resume(best_name, transport)
        took = max(1, int(time.time() - began))
        if given:
            say("✅ " + ", ".join(given) + " start from " + best_name + "'s copy ("
                + f"{gigabytes:.1f} GB in {took}s). " + best_name + " is running again.")
        if len(given) != len(fresh):
            skipped = [name for name in fresh if name not in given]
            say("⚠️ Could not copy to " + ", ".join(skipped)
                + "; those nodes will sync from the network instead.")
        return given

    @staticmethod
    def list_running_containers(transport=None, quiet=False):
        """Returns running container names; quiet is for background polling."""
        local = transport is None or getattr(transport, "kind", "local") == "local"
        # A missing local CLI is expected on a computer used only for SSH targets.
        # Do not turn every status round into another subprocess exception.
        if local and quiet and shutil.which("docker") is None:
            return []

        if transport is not None and not local:
            try:
                res = transport.docker(["ps", "--format", "{{.Names}}"],
                                       timeout=transport.ps_timeout)
                if res.returncode == 0:
                    return (res.stdout or "").splitlines()
                if not quiet:
                    print("⚠️ Docker PS warning/error on " + transport.describe() + ": "
                          + (getattr(res, "stderr", "") or "docker ps failed"))
                return []
            except Exception as e:   # a dead tunnel must not kill the status loop
                if not quiet:
                    print(f"⚠️ Docker PS warning/error on {transport.describe()}: {e}")
                return []

        try:
            res = subprocess.run(
                ["docker", "ps", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=5
            )
            return res.stdout.splitlines() if res.returncode == 0 else []
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            if not quiet:
                print(f"⚠️ Docker PS warning/error: {e}")
            return []
    
    @staticmethod
    def validate_ram_safety(selected_indices, extra_nodes=0):
        """Validates whether the system has enough free RAM to safely host the selected number of nodes."""
        new_nodes = len(selected_indices)
        if new_nodes == 0:
            return True, ""

        total_nodes = new_nodes + max(0, int(extra_nodes))

        vm = psutil.virtual_memory()
        system_ram_gb = vm.total / (1024 ** 3)
        free_ram_gb = vm.available / (1024 ** 3)

        if system_ram_gb <= 10:
            required_per_node = 1.5   # 1536M
        elif system_ram_gb <= 18:
            required_per_node = 2.0   # 2048M
        else:
            required_per_node = 2.15  # 2200M

        total_required_ram = total_nodes * required_per_node
        safe_margin = 3.5 if os.name == "nt" else 2.0
        
        if (free_ram_gb - total_required_ram) < safe_margin:
            max_safe_nodes = max(0, int((free_ram_gb - safe_margin) // required_per_node))
            extra_note = ""
            if extra_nodes:
                extra_note = (
                    f"\n{extra_nodes} node(s) from an earlier deploy are still running"
                    f" and were included in the calculation."
                )
            
            error_msg = (
                f"Insufficient free RAM capacity!\n\n"
                f"Deploying {new_nodes} node(s) requires around {total_required_ram:.1f} GB of RAM allocation"
                f" (including {total_nodes - new_nodes} already running).\n"
                f"Currently free RAM: {free_ram_gb:.1f} GB (System requires {safe_margin} GB margin).\n\n"
                f"Based on your current free memory, you can safely deploy a maximum of {max_safe_nodes} node(s).\n"
                f"Please select fewer nodes to avoid system crash.{extra_note}"
            )
            return False, error_msg

        return True, ""

    @staticmethod
    def compose_path(base_path, transport=None):
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        if remote:
            return base_path.rstrip("/") + "/docker-compose.yml"
        return os.path.join(base_path, "docker-compose.yml")

    @staticmethod
    def _load_compose(base_path, transport=None):
        """Read the current compose file without discarding an existing oracle."""
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        path = DockerManager.compose_path(base_path, transport)
        try:
            if remote:
                result = transport.shell("cat " + transport.remote_quote(path), timeout=30)
                if getattr(result, "returncode", 1) != 0:
                    return None
                text = getattr(result, "stdout", "") or ""
                if isinstance(text, bytes):
                    text = text.decode("utf-8", "replace")
            else:
                with open(path, "r", encoding="utf-8") as handle:
                    text = handle.read()
            data = yaml.safe_load(text)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError, yaml.YAMLError, RuntimeError):
            return None

    @staticmethod
    def _save_compose(base_path, compose, transport=None):
        remote = transport is not None and getattr(transport, "kind", "local") != "local"
        path = DockerManager.compose_path(base_path, transport)
        text = yaml.dump(compose, sort_keys=False)
        if remote:
            transport.write_text(text, path)
        else:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)

    @staticmethod
    def compose_has_service(base_path, service, transport=None):
        compose = DockerManager._load_compose(base_path, transport)
        if not compose or not isinstance(compose.get("services"), dict):
            return False
        return service in compose["services"]

    @staticmethod
    def _oracle_node(service):
        if not isinstance(service, dict):
            return None
        network = str(service.get("network_mode", "") or "")
        match = re.search(r"(?:service|container):(sn\d{2,})", network)
        return match.group(1) if match else None

    @staticmethod
    def attached_oracle_node(base_path, transport=None):
        compose = DockerManager._load_compose(base_path, transport) or {}
        services = compose.get("services", {})
        service = (services.get(DockerManager.ORACLE_SERVICE)
                   if isinstance(services, dict) else None)
        return DockerManager._oracle_node(service)

    @staticmethod
    def _oracle_service(node_name):
        return {
            "image": DockerManager.ORACLE_IMAGE,
            "network_mode": "service:" + node_name,
            "depends_on": [node_name],
            "volumes": ["./oracle/" + node_name + ":/etc/exiom-oracle"],
            "environment": [
                "EXIOM_ORACLE_PASSPHRASE_FILE=/run/secrets/exiom_oracle_passphrase"
            ],
            "secrets": [DockerManager.ORACLE_SECRET],
            "restart": "unless-stopped",
            "mem_limit": "256m",
            "stop_grace_period": "30s",
            "read_only": True,
            "tmpfs": ["/tmp"],
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
        }

    @staticmethod
    def add_oracle_service(base_path, node_name, transport=None):
        """Attach one oracle to an already deployed node, preserving other services."""
        if not DockerManager.NODE_RE.match(str(node_name or "")):
            print("❌ EXIOM Oracle: invalid node name.")
            return False
        compose = DockerManager._load_compose(base_path, transport)
        if compose is None:
            print("❌ EXIOM Oracle: docker-compose.yml is missing or invalid.")
            return False
        services = compose.get("services")
        if not isinstance(services, dict) or node_name not in services:
            print("❌ EXIOM Oracle: deploy " + node_name + " before adding the sidecar.")
            return False
        existing = services.get(DockerManager.ORACLE_SERVICE)
        if existing:
            attached = DockerManager._oracle_node(existing)
            if attached and attached != node_name:
                print("❌ EXIOM Oracle: this compose project already uses " + attached +
                      ". Stop/remove that sidecar before choosing another node.")
                return False
        secrets = compose.get("secrets")
        if not isinstance(secrets, dict):
            secrets = {}
        secrets[DockerManager.ORACLE_SECRET] = {
            "file": "./oracle/secrets/" + node_name + "_passphrase"
        }
        services[DockerManager.ORACLE_SERVICE] = DockerManager._oracle_service(node_name)
        compose["services"] = services
        compose["secrets"] = secrets
        try:
            DockerManager._save_compose(base_path, compose, transport)
            return True
        except (OSError, ValueError, yaml.YAMLError, RuntimeError) as exc:
            print("❌ EXIOM Oracle: could not update docker-compose.yml: " + str(exc))
            return False

    @staticmethod
    def remove_oracle_service(base_path, transport=None):
        """Detach the oracle from compose while retaining its key files on disk."""
        compose = DockerManager._load_compose(base_path, transport)
        if compose is None:
            print("❌ EXIOM Oracle: docker-compose.yml is missing or invalid.")
            return False
        services = compose.get("services")
        if not isinstance(services, dict) or DockerManager.ORACLE_SERVICE not in services:
            return True
        services.pop(DockerManager.ORACLE_SERVICE, None)
        secrets = compose.get("secrets")
        if isinstance(secrets, dict):
            secrets.pop(DockerManager.ORACLE_SECRET, None)
            if secrets:
                compose["secrets"] = secrets
            else:
                compose.pop("secrets", None)
        try:
            DockerManager._save_compose(base_path, compose, transport)
            return True
        except (OSError, ValueError, yaml.YAMLError, RuntimeError) as exc:
            print("❌ EXIOM Oracle: could not update docker-compose.yml: " + str(exc))
            return False

    @staticmethod
    def create_compose(base_path, selected_indices, public_ip, max_out_peers=16, max_in_peers=0,
                       include_indices=None, transport=None, machine_ram_gb=None, state_dir=None):
        """Generates a docker-compose.yml file with resource allocation and peer limits."""
        if not selected_indices:
            return False
        if not public_ip or public_ip == "Unknown":
            print("❌ ERROR: Public IP is unavailable.")
            return False

        wanted = set(selected_indices) | {i for i in (include_indices or ()) if i >= 0}
        # A redeploy must not silently discard an oracle that is already attached
        # to one of the nodes.  Keep its service and its node in the new file.
        existing = DockerManager._load_compose(base_path, transport) or {}
        existing_services = existing.get("services", {})
        preserved_oracle = None
        preserved_secrets = {}
        if isinstance(existing_services, dict):
            preserved_oracle = existing_services.get(DockerManager.ORACLE_SERVICE)
            if preserved_oracle:
                attached = DockerManager._oracle_node(preserved_oracle)
                if attached and DockerManager.NODE_RE.match(attached):
                    wanted.add(int(attached[2:]) - 1)
            existing_secrets = existing.get("secrets", {})
            if isinstance(existing_secrets, dict):
                preserved_secrets = existing_secrets
        wanted = sorted(wanted)
        remote = transport is not None and getattr(transport, "kind", "local") != "local"

        if machine_ram_gb:
            system_ram_gb = float(machine_ram_gb)
        else:
            system_ram_gb = psutil.virtual_memory().total / (1024 ** 3)

        if system_ram_gb <= 10:
            mem_limit = "1536M"
            cpu_quota = 50000
        elif system_ram_gb <= 18:
            mem_limit = "2048M"
            cpu_quota = 75000
        else:
            mem_limit = "2200M"
            cpu_quota = 100000

        uid_gid = transport.uid_gid() if remote else DockerManager.container_uid_gid()

        services = {}
        for i in wanted:
            idx = i + 1
            name = f"sn{idx:02d}"
            
            p2p = 9230 + ((idx - 1) * 10)
            rpc = 9231 + ((idx - 1) * 10)
            quo = 9232 + ((idx - 1) * 10)

            if remote:
                l_path_clean = base_path.rstrip("/") + "/data/" + name
                made, note = transport.prepare_dir(l_path_clean, uid_gid=uid_gid)
                if not made:
                    print(f"❌ ERROR: Failed to create data directory for {name} on "
                          f"{transport.describe()}: {note}")
                    return False
                if note:
                    print(note)
            else:
                l_path_clean = os.path.normpath(os.path.join(base_path, "data", name)).replace("\\", "/")
                try:
                    os.makedirs(l_path_clean, exist_ok=True)
                except OSError as e:
                    print(f"❌ ERROR: Failed to create data directory for {name}: {e}")
                    return False

                perm_warning = DockerManager.prepare_data_dir(l_path_clean, uid_gid=uid_gid)
                if perm_warning:
                    print(perm_warning)

            services[name] = {
                "image": DockerManager.IMAGE,
                "container_name": name,
                "restart": "unless-stopped",
                "ports": [
                    f"127.0.0.1:{rpc}:{rpc}/tcp",  
                    f"0.0.0.0:{p2p}:{p2p}/tcp",
                    f"0.0.0.0:{quo}:{quo}/tcp",
                    f"0.0.0.0:{quo}:{quo}/udp"
                ],
                "cpu_period": 100000,
                "cpu_quota": cpu_quota,
                "mem_limit": mem_limit,
                "volumes": [
                    {"type": "bind", "source": l_path_clean, "target": "/data"}
                ],
                "command": (
                    f"--service-node --data-dir=/data "
                    f"--p2p-bind-port={p2p} "
                    f"--rpc-admin=0.0.0.0:{rpc} "
                    f"--confirm-external-bind "
                    f"--service-node-public-ip={public_ip} "
                    f"--quorumnet-port={quo} "
                    f"--add-priority-node=seed-1.xeqmlabs.com:9230 "
                    f"--out-peers={max_out_peers} "
                    f"--in-peers={max_in_peers} "
                    f"--non-interactive --log-level=0"
                )
            }
        
        try:
            payload = {"services": services}
            if preserved_oracle:
                services[DockerManager.ORACLE_SERVICE] = preserved_oracle
                if preserved_secrets:
                    payload["secrets"] = preserved_secrets
            text = yaml.dump(payload, sort_keys=False)
            if remote:
                transport.write_text(text, base_path.rstrip("/") + "/docker-compose.yml")
            else:
                compose_path = os.path.join(base_path, "docker-compose.yml")
                with open(compose_path, "w", encoding="utf-8") as f:
                    f.write(text)
            DockerManager.record_deployed(state_dir or base_path,
                                          DockerManager.names_from_indices(wanted))
            return True
        except (IOError, OSError, yaml.YAMLError, RuntimeError, ValueError) as e:
            print(f"❌ ERROR: Failed to create docker-compose.yml: {e}")
            return False

    @staticmethod
    def compose_up(path, services=None, remove_orphans=False, force_recreate=False, timeout=None,
                   transport=None):
        """Starts Docker nodes in background with timeout protection."""
        args = ["compose", "up", "-d"]
        if force_recreate:
            args.append("--force-recreate")
        if remove_orphans:
            args.append("--remove-orphans")
        if services:
            services = list(services)
            # If an oracle was attached earlier, include it in normal deploy and
            # update operations too.  Its depends_on starts the node first.
            if (DockerManager.compose_has_service(
                    path, DockerManager.ORACLE_SERVICE, transport=transport)
                    and DockerManager.ORACLE_SERVICE not in services):
                services.append(DockerManager.ORACLE_SERVICE)
            args.extend(services)

        if transport is not None and getattr(transport, "kind", "local") != "local":
            try:
                return transport.docker(args, cwd=path,
                                        timeout=timeout or DockerManager.UP_TIMEOUT)
            except Exception as e:
                return subprocess.CompletedProcess(
                    ["docker"] + args, 1, "", f"Docker compose up failed on "
                    + transport.describe() + f": {e}"
                )

        cmd = ["docker"] + args
        try:
            return subprocess.run(
                cmd,
                cwd=path,
                capture_output=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=timeout or DockerManager.UP_TIMEOUT  # covers the first image pull
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            return subprocess.CompletedProcess(
                cmd, 1, b"", f"Docker compose up failed: {e}".encode()
            )

    @staticmethod
    def compose_down(path, transport=None):
        """Stops Docker nodes with timeout protection."""
        if transport is not None and getattr(transport, "kind", "local") != "local":
            try:
                return transport.docker(["compose", "down"], cwd=path,
                                        timeout=DockerManager.DOWN_TIMEOUT)
            except Exception as e:
                return subprocess.CompletedProcess(
                    ["docker", "compose", "down"], 1, "",
                    f"Docker compose down failed on {transport.describe()}: {e}"
                )
        try:
            return subprocess.run(
                ["docker", "compose", "down"],
                cwd=path,
                capture_output=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=DockerManager.DOWN_TIMEOUT
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            return subprocess.CompletedProcess(
                ["docker", "compose", "down"], 1, b"", f"Docker compose down failed: {e}".encode()
            )
