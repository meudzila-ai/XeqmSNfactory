import json
import os
import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from docker_mgr import DockerManager
from exiomnet import ExiomNet
from oracle import ExiomOracle

class Controller:
    def __init__(self, app, logger_widget=None):
        self.app = app
        self.logger = logger_widget
        
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ControllerWorker")

    def log(self, message):
        """Helper method to handle logging safely."""
        if self.logger:
            self.logger.log(message)
        else:
            print(message)

    @staticmethod
    def _stderr_text(result):
        """Returns stderr from a CompletedProcess as text, whatever came back."""
        err = getattr(result, "stderr", None)
        if not err:
            return "Unknown error"
        if isinstance(err, bytes):
            return err.decode(errors="replace")
        return str(err)

    @staticmethod
    def docker_hint(stderr):
        """One plain sentence for the docker answers people actually run into."""
        text = str(stderr or "").lower()
        if ("failed to connect to the docker api" in text
                or "cannot connect the docker daemon" in text
                or "is it running" in text
                or "daemon not running" in text):
            return ("Docker itself is not answering on that computer. Start Docker "
                    "Desktop (on a server: sudo systemctl start docker) and press "
                    "DEPLOY again - the nodes themselves are fine.")
        if "already in use by container" in text or "name conflict" in text:
            return ("A container with that name was created from a different "
                    "folder. Point the Deployment Directory at the folder those "
                    "nodes came from, or DELETE the node once and deploy again.")
        if ("no configuration file provided" in text
                or "no such file or directory" in text):
            return ("That folder has no docker-compose.yml. Deploy from the folder "
                    "the nodes came from, or let DEPLOY create the files here.")
        if "permission denied" in text and "docker" in text:
            return ("The login on that computer is not allowed to use Docker. "
                    "Add it to the group: sudo usermod -aG docker $USER, then log "
                    "out and back in.")
        if ("pull access denied" in text or "manifest unknown" in text
                or "no such image" in text):
            return ("The node image could not be downloaded there. Check that "
                    "computer's internet connection and run DEPLOY once more.")
        return ""

    def stop_oracle_for_nodes(self, transport, names, local_base=None):
        """Stop an attached oracle before stopping/deleting its node."""
        remote = getattr(transport, "kind", "local") != "local"
        base = transport.work_dir() if remote else transport.work_dir(local_base)
        if not base:
            return True
        attached = DockerManager.attached_oracle_node(base, transport=transport)
        if attached not in names:
            return True
        if not DockerManager.compose_has_service(
                base, DockerManager.ORACLE_SERVICE, transport=transport):
            return True
        result = transport.docker(
            ["compose", "stop", DockerManager.ORACLE_SERVICE],
            cwd=base, timeout=120,
        )
        if getattr(result, "returncode", 1) != 0:
            self.log("⚠️ Could not stop the attached EXIOM Oracle sidecar: "
                     + self._stderr_text(result))
            return False
        self.log("ℹ️ Attached EXIOM Oracle sidecar stopped before the node action.")
        return True

    def _recreate_oracle(self, path, transport=None):
        """Recreate an attached sidecar after its node may have been replaced."""
        if not DockerManager.compose_has_service(
                path, DockerManager.ORACLE_SERVICE, transport=transport):
            return True
        result = DockerManager.compose_up(
            path, services=[DockerManager.ORACLE_SERVICE], force_recreate=True,
            transport=transport,
        )
        if getattr(result, "returncode", 1) != 0:
            self.log("⚠️ Nodes started, but the EXIOM Oracle sidecar could not be recreated: "
                     + self._stderr_text(result))
            return False
        return True

    def deploy_nodes(self, path, selected_indices, public_ip, max_out_peers=16, max_in_peers=0,
                     known_running=None, seed_chain=False):
        """Generates compose file and deploys selected docker nodes with peer limits."""
        self.log(f"Starting deployment for {len(selected_indices)} nodes...")

        tracked = DockerManager.load_deployed(path, fallback_names=known_running)
        include = DockerManager.indices_from_names(tracked)
        kept = sorted(set(DockerManager.names_from_indices(include))
                      - set(DockerManager.names_from_indices(selected_indices)))
        if kept:
            self.log(f"Keeping previously deployed node(s) in the compose file: {', '.join(kept)}")

        if DockerManager.create_compose(path, selected_indices, public_ip, max_out_peers,
                                        max_in_peers, include_indices=include):
            self.log("Docker-compose file generated successfully.")
            services = [f"sn{i + 1:02d}" for i in selected_indices]
            if seed_chain:
                try:
                    DockerManager.seed_new_nodes(services, path, log=self.log)
                except Exception as exc:                   # noqa: BLE001
                    self.log("⚠️ Could not copy an existing chain here: " + str(exc))
            result = DockerManager.compose_up(path, services=services, remove_orphans=True)
            if result.returncode == 0:
                self.log("Nodes started in background.")
                self._recreate_oracle(path)
                return True
            else:
                stderr = self._stderr_text(result)
                advice = self.docker_hint(stderr)
                if "timed out" in stderr.lower():
                    advice = ("The image download may still be running; start the "
                              "nodes again once 'docker compose pull' has finished.")
                self.log(f"Error starting nodes: {stderr}")
                if advice:
                    self.log("   → " + advice)
                return False
        else:
            self.log("Critical Error: Failed to generate compose file.")
            return False

    @staticmethod
    def target_notes(local_base, transport):
        """Local folder where this app keeps its own notes about one server."""
        return os.path.join(local_base, ".targets", transport.mirror_name())

    @staticmethod
    def _ram_tier(ram_gb):
        """Same memory profile the compose file uses, so the check matches it."""
        if ram_gb <= 10:
            return 1.5
        if ram_gb <= 18:
            return 2.0
        return 2.15

    def target_probe(self, transport, show=True):
        """Asks one machine what it can run and writes the answer in the log."""
        info = transport.probe()
        if show:
            if info.get("docker_ok"):
                self.log(f"{transport.describe()}: Docker {info.get('docker_version', '')}, "
                         f"compose {info.get('compose_version') or 'not found'}, "
                         f"{round(int(info.get('ram_mb', 0) or 0) / 1024.0, 1)} GB RAM, "
                         f"{info.get('cores', '?')} cores.")
            else:
                self.log(f"{transport.describe()}: Docker is not usable there yet.")
            for problem in info.get("problems", []):
                self.log("  → " + problem)
            if not info.get("problems"):
                self.log(f"{transport.describe()} is ready for nodes "
                         f"(folder {transport.work_dir()}).")
        return info

    def deploy_target(self, transport, local_base, selected_indices, public_ip,
                      max_out_peers=16, max_in_peers=0, known_running=None,
                      seed_chain=False):
        """Deploys the nodes of one target: this computer, or one server."""
        if getattr(transport, "kind", "local") == "local":
            return self.deploy_nodes(local_base, selected_indices, public_ip,
                                     max_out_peers, max_in_peers, known_running,
                                     seed_chain)

        remote_base = transport.work_dir()
        notes = self.target_notes(local_base, transport)

        self.log(f"Checking {transport.describe()} ...")
        info = transport.probe()
        for problem in info.get("problems", []):
            self.log("  → " + problem)
        if not info.get("ok"):
            self.log(f"Nothing was started on {transport.describe()} — fix the points above first.")
            return False

        ram_gb = int(info.get("ram_mb", 0) or 0) / 1024.0
        if ram_gb:
            need = len(selected_indices) * self._ram_tier(ram_gb)
            if need > ram_gb * 0.8:
                self.log(f"⚠️ {transport.describe()} has {round(ram_gb)} GB RAM and "
                         f"{len(selected_indices)} node(s) want about {round(need, 1)} GB. "
                         f"Fewer nodes on this server will run more steadily.")

        node_ip = public_ip
        detected_ip = transport.public_ip()
        if detected_ip:
            if detected_ip != public_ip:
                self.log(f"ℹ️ Nodes on {transport.short} will announce {detected_ip}, "
                         f"the address of that server.")
            node_ip = detected_ip
        else:
            self.log(f"⚠️ Could not learn the public address of {transport.describe()} from "
                     f"itself, so nodes there will use {public_ip}. That is only right if "
                     f"it is the address of that server.")

        tracked = DockerManager.load_deployed(notes, fallback_names=known_running)
        include = DockerManager.indices_from_names(tracked)
        kept = sorted(set(DockerManager.names_from_indices(include))
                      - set(DockerManager.names_from_indices(selected_indices)))
        if kept:
            self.log(f"Keeping previously deployed node(s) on {transport.short}: "
                     f"{', '.join(kept)}")

        services = [f"sn{i + 1:02d}" for i in selected_indices]
        self.log(f"Sending the node plan to {transport.describe()} ({remote_base}) ...")
        if not DockerManager.create_compose(remote_base, selected_indices, node_ip,
                                            max_out_peers, max_in_peers,
                                            include_indices=include, transport=transport,
                                            machine_ram_gb=ram_gb or None, state_dir=notes):
            self.log(f"Critical Error: Failed to prepare the nodes on {transport.describe()}.")
            return False

        self.log("Starting the nodes on " + transport.describe()
                 + " — the first time the image is downloaded there too, "
                 "that can take a few minutes.")
        if seed_chain:
            try:
                DockerManager.seed_new_nodes(services, remote_base, transport=transport,
                                             log=self.log)
            except Exception as exc:                       # noqa: BLE001
                self.log("⚠️ Could not copy an existing chain there: " + str(exc))
        result = DockerManager.compose_up(remote_base, services=services, remove_orphans=True,
                                          transport=transport)
        if result.returncode == 0:
            self.log(f"Nodes started on {transport.describe()}.")
            self._recreate_oracle(remote_base, transport=transport)
            return True
        self.log(f"Error starting nodes on {transport.describe()}: "
                 + self._stderr_text(result))
        advice = self.docker_hint(self._stderr_text(result))
        if advice:
            self.log("   → " + advice)
        return False

    def deploy_groups(self, groups, local_base, public_ip, max_out_peers=16, max_in_peers=0,
                      known_running_by_target=None, seed_chain=False):
        """Deploys nodes to several machines, one after another."""
        known_running_by_target = known_running_by_target or {}
        results = []
        for transport, indices in groups:
            if not indices:
                continue
            names = ", ".join(f"sn{i + 1:02d}" for i in indices)
            self.log("—— {0}: {1} ——".format(transport.describe(), names))
            ok = self.deploy_target(transport, local_base, indices, public_ip,
                                    max_out_peers, max_in_peers,
                                    known_running_by_target.get(transport.identity),
                                    seed_chain)
            results.append((transport, ok))
        failed = [transport.describe() for transport, ok in results if not ok]
        if failed:
            self.log("❌ Not finished on: " + ", ".join(failed))
        elif results:
            self.log("✅ Every target in this deploy is done.")
        return results

    def stop_target(self, transport, local_base):
        """Stops the nodes of one target without deleting their data."""
        if getattr(transport, "kind", "local") == "local":
            return DockerManager.compose_down(local_base)
        return DockerManager.compose_down(transport.work_dir(), transport=transport)

    def target_running(self, transport):
        """Names of the containers running on one target."""
        return DockerManager.list_running_containers(transport)

    @staticmethod
    def _as_text(value):
        """Text from a command result, whether it came back as bytes or as text."""
        if isinstance(value, bytes):
            return value.decode(errors="replace")
        return str(value or "")

    NODE_INSPECT = ("{{.State.Status}}|{{.State.ExitCode}}|{{.State.StartedAt}}"
                    "|{{.State.FinishedAt}}|{{.RestartCount}}|{{.Config.Image}}"
                    "|{{.HostConfig.RestartPolicy.Name}}")

    @staticmethod
    def _pretty_time(stamp):
        """A docker timestamp as something readable, or 'never'."""
        stamp = str(stamp or "").strip()
        if not stamp or stamp.startswith("0001-01-01"):
            return "never"
        return stamp.replace("T", " ")[:19] + (" UTC" if stamp.endswith("Z") else "")

    def node_status(self, transport, name):
        """What one computer really says about one node, as lines for the log."""
        lines = []
        try:
            result = transport.docker(["inspect", "--format", self.NODE_INSPECT,
                                       str(name)],
                                      timeout=transport.ps_timeout + 30)
        except Exception as exc:
            return ["❌ " + str(name) + " on " + transport.describe()
                    + ": could not be reached (" + str(exc) + ")"]
        code = getattr(result, "returncode", 1)
        out = self._as_text(getattr(result, "stdout", "")).strip()
        err = self._as_text(getattr(result, "stderr", "")).strip()
        if not out:
            lines = ["🧾 " + str(name) + " on " + transport.describe()
                     + ": NO SUCH NODE there - it was never deployed on this "
                       "computer, or it was deleted. Tick it in that computer's "
                       "block and press DEPLOY."]
            if code != 0 and err:
                lines.append("    docker said: " + err.splitlines()[0])
            return lines
        parts = [part.strip() for part in out.split("|")]
        parts += [""] * (7 - len(parts))
        state, exit_code, started, finished, restarts, image, policy = parts[:7]
        head = "🧾 " + str(name) + " on " + str(transport.name) + ": "
        if state == "running":
            head += ("RUNNING since " + self._pretty_time(started) + ", restarted "
                     + (restarts or "0") + " time(s)")
        elif state == "restarting":
            head += ("RESTARTING again and again (exit code " + (exit_code or "?")
                     + ", " + (restarts or "0") + " restarts so far): the node is "
                       "crashing - the lines below usually say why")
        else:
            head += (str(state).upper() + " (exit code " + (exit_code or "?")
                     + ", stopped " + self._pretty_time(finished) + ", "
                     + (restarts or "0") + " restarts)")
        head += " | image " + (image or "?") + " | restart policy " + (policy or "?")
        lines.append(head)
        tail = 6 if state == "running" else 14
        try:
            text = self.target_logs(transport, str(name), lines=tail)
        except Exception:
            text = ""
        body = [line.rstrip() for line in str(text).splitlines() if line.strip()]
        if body:
            lines.append("    last " + str(min(tail, len(body))) + " log line(s):")
            lines.extend("      " + line for line in body[-tail:])
        else:
            lines.append("    (no log output yet)")
        return lines

    def target_logs(self, transport, name, lines=200):
        """The last lines of one node's log, wherever that node lives."""
        result = transport.docker(["logs", "--tail", str(int(lines)), str(name)],
                                  timeout=transport.ps_timeout + 20)
        text = (self._as_text(getattr(result, "stdout", ""))
                + self._as_text(getattr(result, "stderr", "")))
        if result.returncode != 0 and not text.strip():
            return "Could not read the log of " + str(name) + " on " + transport.describe()
        return text

    @staticmethod
    def _remote_digest(image_name):
        """Returns the remote image digest, or None if the registry check fails."""
        try:
            res = subprocess.run(
                ["docker", "buildx", "imagetools", "inspect", image_name,
                 "--format", "{{.Digest}}"],
                capture_output=True, text=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=30
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception:
            pass

        try:
            res = subprocess.run(
                ["docker", "manifest", "inspect", image_name],
                capture_output=True, text=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=30
            )
            if res.returncode == 0:
                data = json.loads(res.stdout)
                if isinstance(data, dict):
                    if data.get("config", {}).get("digest"):
                        return data["config"]["digest"]
                    manifests = data.get("manifests")
                    if manifests and manifests[0].get("digest"):
                        return manifests[0]["digest"]
        except Exception:
            pass

        return None

    def check_for_updates(self, path):
        """Checks GHCR registry for a new image digest using cached digest comparison."""
        self.log("🔍 Checking for XeqM SN Docker image updates...")
        
        if not path:
            self.log("❌ Update check failed: Folder path is empty.")
            return "error"

        try:
            remote_digest = self._remote_digest(DockerManager.IMAGE)
            if not remote_digest:
                self.log("⚠️ Remote registry check failed (connection issue).")
                return "error"

            cache_path = os.path.join(path, ".last_image_digest")

            cached_data = ""
            if os.path.exists(cache_path):
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached_data = f.read().strip()

            if not cached_data:
                with open(cache_path, "w", encoding="utf-8") as f:
                    f.write(remote_digest)
                return "baseline"

            if remote_digest == cached_data:
                self.log("ℹ️ Docker image is already up to date.")
                return "no_update"

            self.log("✨ New Docker image version detected on registry!")
            return "update"

        except Exception as e:
            self.log(f"❌ Update check error: {str(e)}")
            return "error"

    def apply_update(self, path):
        """Pulls latest image layers, updates cache, and recreates running containers."""
        self.log("🚀 Downloading update and restarting Docker containers...")

        if not path or not os.path.isdir(path):
            self.log("❌ Update aborted: the deployment folder does not exist.")
            return False

        if not os.path.exists(os.path.join(path, "docker-compose.yml")):
            self.log("❌ Update aborted: no docker-compose.yml in this folder. "
                     "Deploy the nodes first.")
            return False

        try:
            pull_res = subprocess.run(
                ["docker", "compose", "pull"],
                cwd=path, capture_output=True, text=True,
                creationflags=DockerManager._get_creationflags(),
                timeout=DockerManager.PULL_TIMEOUT
            )
            if pull_res.returncode != 0:
                self.log(f"❌ Failed to download the update: {self._stderr_text(pull_res).strip()}")
                return False

            remote_digest = self._remote_digest(DockerManager.IMAGE)
            if remote_digest:
                cache_path = os.path.join(path, ".last_image_digest")
                try:
                    with open(cache_path, "w", encoding="utf-8") as f:
                        f.write(remote_digest)
                except OSError as e:
                    self.log(f"⚠️ Could not update the digest cache: {e}")

            up_res = DockerManager.compose_up(path, force_recreate=True,
                                              timeout=DockerManager.UP_TIMEOUT)
            if up_res.returncode == 0:
                self.log("✅ Docker nodes successfully updated and restarted!")
                return True

            self.log(f"❌ Image downloaded but the containers did not restart: "
                     f"{self._stderr_text(up_res).strip()}")
            return False
        except Exception as e:
            self.log(f"❌ Error applying update: {e}")
            return False
    def exiomnet_join(self, path, names, public_ip, listen_ip=None):
        """Sets up the relay for the selected nodes on the machine running this."""
        if not path or not os.path.isdir(path):
            self.log("❌ EXIOMnet aborted: the deployment folder does not exist.")
            return False
        if not names:
            self.log("❌ EXIOMnet aborted: no service node selected.")
            return False
        self.log(f"Preparing EXIOMnet relay for: {', '.join(sorted(names))}")
        return ExiomNet.install(path, names, public_ip, log=self.log, listen_ip=listen_ip)

    def exiomnet_script(self, path, names, public_ip):
        """Writes the server-side script for people managing this from Windows."""
        return ExiomNet.write_script(path, ExiomNet.plan_nodes(names, path, public_ip),
                                     public_ip)

    def exiomnet_status(self, names, path):
        """Logs one line per node: relay unit state plus what the node reports."""
        rows = ExiomNet.status(names, path)
        if not rows:
            self.log("No service node selected.")
            return rows
        if not ExiomNet.is_linux():
            self.log("The relay units live on the Linux server — open the server itself to see"
                     " their state. What is checked here: the node socket and its RPC answer.")
        for row in rows:
            if row["active"] is None:
                state = "unknown (open the server itself to see it)"
            else:
                state = "running" if row["active"] else "stopped"
            ping = row["last_ping"]
            if ping:
                age = max(0, int(time.time()) - int(ping))
                heard = (f"node hears the relay ({age}s ago)" if age < 1800
                         else f"node last heard it {age // 60} min ago")
            else:
                heard = "no answer from the node RPC"
            missing = "" if row["socket_present"] else ", node socket missing"
            self.log(f"  {row['node']}: relay {state}, udp {row['port']}{missing} — {heard}")
        return rows

    def exiomnet_leave(self, names):
        """Disables the relays only."""
        return ExiomNet.uninstall(names, log=self.log)

    def exiomnet_join_groups(self, groups):
        """Joins EXIOMnet on every machine in the selection."""
        results = []
        for transport, names, base, ip in groups:
            if not names:
                continue
            self.log("—— EXIOMnet on " + transport.describe() + ": "
                     + ", ".join(sorted(names)) + " ——")
            if getattr(transport, "kind", "local") == "local":
                ok = self.exiomnet_join(base, names, ip)
            else:
                ok = self._exiomnet_join_remote(transport, names, ip)
            results.append((transport, ok))
        failed = [t.describe() for t, ok in results if not ok]
        if failed:
            self.log("❌ EXIOMnet not joined on: " + ", ".join(failed))
        elif results:
            self.log("✅ EXIOMnet relay is set up on every selected machine.")
        return not failed and bool(results)

    def _root_runner(self, transport):
        """'bash' when the ssh user is root, 'sudo -n bash' otherwise."""
        probe = transport.shell("id -u", timeout=30)
        if probe is not None and self._as_text(getattr(probe, "stdout", "")).strip() == "0":
            return "bash"
        return "sudo -n bash"

    def _exiomnet_join_remote(self, transport, names, public_ip):
        base = transport.work_dir()
        if not base:
            self.log("❌ EXIOMnet: could not find the project folder on "
                     + transport.describe() + ".")
            return False
        plans = ExiomNet.plan_nodes(names, base, public_ip)
        script = ExiomNet.build_script(plans, public_ip)
        if not ExiomNet.verify_script_checksum(script):
            self.log("❌ EXIOMnet: this app's script failed its own checksum check."
                     " Update the app from git and try again.")
            return False
        remote_script = base.rstrip("/") + "/" + ExiomNet.SCRIPT_NAME
        try:
            transport.write_text(script, remote_script)
        except Exception as e:
            self.log("❌ EXIOMnet: could not upload the script to "
                     + transport.describe() + ": " + str(e))
            return False
        runner = self._root_runner(transport)
        self.log("Running the setup on " + transport.describe()
                 + " (downloads the relay package, about a minute)...")
        result = transport.shell(runner + " " + shlex.quote(remote_script), timeout=1800)
        text = (self._as_text(getattr(result, "stdout", ""))
                + "\n" + self._as_text(getattr(result, "stderr", "")))
        for line in text.splitlines():
            if line.strip():
                self.log("  " + line)
        code = getattr(result, "returncode", 1)
        if code == 0:
            self.log("✅ EXIOMnet relay is running on " + transport.describe()
                     + " for: " + ", ".join(sorted(names)))
            self.log("The EXIOMnet column fills in after the next uptime proof (~20 min).")
            return True
        if "password is required" in text or "sudo" in text.lower():
            self.log("❌ The server user needs root for systemd. Either use the root"
                     " user for ssh, or give it passwordless sudo, then run again.")
        return False

    def exiomnet_leave_groups(self, groups):
        """groups: [(transport, names)] — disables relays wherever they run."""
        results = []
        for transport, names in groups:
            if not names:
                continue
            self.log("—— Leaving EXIOMnet on " + transport.describe() + ": "
                     + ", ".join(sorted(names)) + " ——")
            if getattr(transport, "kind", "local") == "local":
                ok = ExiomNet.uninstall(names, log=self.log)
            else:
                ok = True
                runner = "" if self._root_runner(transport) == "bash" else "sudo -n "
                for name in sorted(names):
                    unit = ExiomNet.UNIT + str(name)
                    res = transport.shell(runner + "systemctl disable --now " + unit,
                                          timeout=120)
                    if getattr(res, "returncode", 1) != 0:
                        ok = False
                        self.log("  ⚠️ " + name + ": could not stop " + unit
                                 + " (it may never have been joined).")
                    else:
                        self.log("  Relay stopped for " + name + ".")
            results.append((transport, ok))
        return all(ok for _t, ok in results) and bool(results)

    def exiomnet_status_groups(self, groups, local_base):
        """groups: [(transport, names)] — one honest line per node per machine."""
        for transport, names in groups:
            if not names:
                continue
            self.log("—— EXIOMnet on " + transport.describe() + " ——")
            if getattr(transport, "kind", "local") == "local":
                self.exiomnet_status(names, local_base)
                continue
            runner = "" if self._root_runner(transport) == "bash" else "sudo -n "
            for name in sorted(names):
                unit = ExiomNet.UNIT + str(name)
                rpc = "http://127.0.0.1:%d/json_rpc" % ExiomNet.rpc_port_for(name)
                probe = "; ".join([
                    "systemctl is-active --quiet " + unit + " && echo UP || echo DOWN",
                    "journalctl -u " + unit + " -n 60 --no-pager 2>&1"
                    " | grep -c 'not a registered service node' || true",
                    "curl -s --max-time 5 " + rpc + " -H 'Content-Type: application/json'"
                    " -d '{\"jsonrpc\":\"2.0\",\"id\":\"0\",\"method\":\"get_info\"}'"
                    " | grep -o '\"last_session_router_ping\":[0-9]*' | tail -1 || true",
                ])
                res = transport.shell(runner + probe, timeout=90)
                lines = [line.strip() for line in
                         self._as_text(getattr(res, "stdout", "")).splitlines() if line.strip()]
                running = bool(lines) and lines[0] == "UP"
                waiting = len(lines) > 1 and lines[1].isdigit() and int(lines[1]) > 0
                ping = 0
                if len(lines) > 2 and ":" in lines[2]:
                    digits = lines[2].rsplit(":", 1)[-1]
                    ping = int(digits) if digits.isdigit() else 0
                heard = ""
                if ping:
                    age = max(0, int(time.time()) - ping)
                    heard = (" - node hears the relay (%ds ago)" % age if age < 1800
                             else " - node last heard it %d min ago" % (age // 60))
                elif running:
                    heard = " - the node has not answered it yet"
                self.log("  " + name + ": relay "
                         + ("running" if running else "not running")
                         + " on " + transport.short + heard)
                if waiting:
                    self.log("      " + name + ": the network does not accept this relay yet -"
                             " this node is not a registered service node on the chain, so the"
                             " relay waits. It joins by itself once the node is active.")
        return True

    def oracle_action(self, transport, node_name, action, local_base=None):
        """Run one explicit oracle lifecycle operation on a local or SSH target."""
        return ExiomOracle.run(
            transport, node_name, action, local_base=local_base, log=self.log
        )

    def run_async(self, func, callback=None, *args):
        """Universal thread wrapper to run functions in the background."""
        def worker():
            try:
                res = func(*args)
                if callback and getattr(self.app, 'running', True):
                    ui_queue = getattr(self.app, 'ui_queue', None)
                    if ui_queue is not None:
                        ui_queue.put((callback, (res,)))
                    else:
                        self.app.root.after(0, callback, res)
            except Exception as e:
                self.log(f"General error in async task: {e}")
                if callback and getattr(self.app, 'running', True):
                    ui_queue = getattr(self.app, 'ui_queue', None)
                    if ui_queue is not None:
                        ui_queue.put((callback, (False,)))
                    else:
                        self.app.root.after(0, callback, False)

        self._executor.submit(worker)

    def shutdown(self):
        """Safely shuts down the thread pool without waiting for blocking tasks."""
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception as e:
            print(f"Error shutting down controller executor: {e}")
