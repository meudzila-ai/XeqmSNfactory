# XeqM SN Factory

A simple app that sets up, runs, and watches over your XeqM service nodes for you. Instead of typing long commands, you just click buttons. It runs on **Windows** and **Linux**, and can manage nodes **on your own computer** and **on remote servers over SSH** from the exact same window.

---

## ⚠️ Warning — Use at Your Own Risk

* **Beta Software:** This app is still in testing and may have bugs or act unexpectedly.
* **No Liability:** The author is not responsible for any lost funds, system issues, or damages.
* **Your Responsibility:** Staking involves real money. Always test with a single node first, check the console logs, and keep your `.keys` files safe and private.

---

## What It Does

* **Run Nodes Anywhere:** Start and manage nodes on this computer, on Ubuntu servers over SSH, or both at the same time.
* **Auto-Watchdog:** Automatically restarts a node if it crashes, on both your PC and remote servers.
* **Live Status:** Shows sync progress, blockchain height, and connected peers (green = running, red = stopped/error, grey = not set up).
* **Built-in Wallet & Staking:** Opens the wallet-cli right on the machine where the node lives (even over SSH) and creates ready-to-copy registration commands.
* **EXIOMnet Support:** Connects nodes behind home routers using relay services (requires forwarding **UDP 1190** and **UDP 1192** on your router; Linux only, or from Windows via SSH to a Linux server).
* **EXIOM Oracle Sidecar:** Optional Docker sidecar for one selected service node, with explicit INIT, ENROLL, START, STATUS, STOP and REMOVE actions (Linux only, or from Windows via SSH to a Linux server).
---

## Before You Start

**If running nodes on THIS computer:**
* **Python 3** (tick *"Add Python to PATH"* during installation on Windows).
* **Docker Desktop** (Windows) or **Docker** (Linux), installed and running in the background.
* A folder on your PC to store node data.

**If running nodes on a REMOTE server (Ubuntu):**
* **Python 3** on your PC (you do **not** need Docker or a data folder on your PC).
* An Ubuntu server with Docker already installed.
* Your server's IP/address, login name, and **SSH key file** (the app uses your SSH key instead of a password).

---

## How to Start the Program (Running From Files, Not Binaries)

If you don't want to use pre-built binary executables and prefer running the program directly from the source files, follow these steps:

### On Windows
Open PowerShell in the project folder and run:
```powershell
python -m pip install -r requirements.txt
python ui.py
```
*(Make sure Docker Desktop is running first if you host nodes on this PC.)*

### On Linux
Open a terminal in the project folder and run:
```bash
sudo apt install python3-tk
python3 -m pip install -r requirements.txt
sudo systemctl start docker
python3 ui.py
```
*(Note: On Linux, the wallet opens in a terminal window, so make sure a terminal app like `gnome-terminal`, `konsole`, `xfce4-terminal`, or `xterm` is installed.)*

---

## Quick Start Guide

### 1. Deploy Nodes on This Computer
1. Start Docker Desktop (or the Docker service on Linux) and launch the app.
2. Choose a folder in **📂 Deployment Directory**.
3. In **🖥️ Node Manager Selection**, set how many nodes you want (**SN here**) and tick their boxes.
4. Click **DEPLOY NODES** and watch the progress in **📝 Console Logs** at the bottom.

### 2. Deploy Nodes on a Server (SSH)
1. In **🌐 Where Nodes Run**, click **+ Add SSH server**.
2. Fill in a **Name**, **Host** (server IP), **User**, **Port** (`22`), your **SSH Key file**, and **Folder on the server** (leave `~/xeqm`).
3. Click **TEST CONNECTION** to verify Docker is reachable, then click **SAVE**.
4. In the server's block, set how many nodes you want, tick them, and click **DEPLOY NODES**.

### 3. Wallet & Staking Registration
*(Wait until a node reaches **100% synced** first.)*
1. Click **OPEN WALLET CLI** and select your node (it opens locally or over SSH automatically).
2. Enter your **WALLET FILENAME**, choose **OPEN EXISTING** or **CREATE NEW**, and click **LAUNCH WALLET CLI**.
3. Under **REGISTRATION**, enter your **Reward Wallet Address** and **Staking Amount**, then click **GENERATE REGISTRATION COMMANDS**.
4. Click a generated command line to copy it, paste it into the wallet window, and press Enter to confirm.

---

## EXIOM Oracle Sidecar

The oracle is optional and is separate from EXIOMnet. Deploy the node first, then select one node and use **ORACLE INIT**, **ORACLE ENROLL**, **ORACLE START** and **ORACLE STATUS** in that order. **ORACLE STOP** stops only the sidecar; **ORACLE REMOVE** also detaches it from compose but keeps its key files.

This update aligns the sidecar workflow with current operator notes and clarifies expected polling/enrollment behavior:

* **Windows:** Docker Desktop must use **Linux containers**, and the deployment folder must be shared with Docker Desktop. The app checks the container OS before setup.
* **Linux:** Use local Docker or an SSH server. The sidecar runs as uid/gid `10001`; setup assigns that ownership through a one-off Docker command, so host `chown`/`sudo` is not required for this step.
* **Enrollment & Committee Seating:** The node must be registered, staked, active, and synced before enrollment. Committee admission happens separately on-chain via the owner Safe (with a timelock). Until your address is seated, `403 Forbidden: Address is not a member registered with the gate` (or `enrolled, awaiting seating` in newer builds) is expected platform-side gating, not a broken install.
* **Founder Operator Rules:** One seat per operator, self-hosted/own VPS only, and diverse infrastructure. Managed node-as-a-service platforms are not eligible.
* **Docker Path Only:** This app implements the Docker path only. It pulls the official GHCR image; it does not install bare-metal binaries or run the Linux installer. The official image build verifies release checksums; this app does not independently verify a checksum on every pull. The separate installer/bare-metal path may use `network_mode: host`; this app only attaches to Docker Compose node services.
* **Status Checks:** `STATUS` also reads the public config, roster counts, and readiness endpoints; it does not print keys or the full roster.
* **Backups:** Back up `oracle/<node>/config.key.enc` and `oracle/secrets/<node>_passphrase` offline. Never run `INIT` again for an enrolled seat, and never post either file.

---

## Quick Troubleshooting

* **"Docker is not running":** Start Docker Desktop (Windows) or run `sudo systemctl start docker` (Linux); the app will reconnect automatically.
* **Node square is grey:** The node isn't created on that machine yet—tick its checkbox and click **DEPLOY NODES**.
* **"Could not reach" server:** Double-check your server's IP, username, and SSH key file path, then click **TEST CONNECTION**.
* **Registration fails:** Ensure the node is 100% synced, the staking amount is right, and your `XEQM...` wallet address was pasted completely with no extra spaces.
* **Enrollment `Permission denied (os error 13)`:** Make sure `--enroll` points to your node-specific config file (for example, `sudo exiom-oracle --config /etc/exiom-oracle/snode-9251.toml --enroll`) rather than the default path.
