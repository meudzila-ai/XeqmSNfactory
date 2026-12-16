"""The places a service node can live: this computer and your SSH servers."""

import json
import os
import re

import colors
from ssh_transport import LocalTransport, SSHTransport

STATE_NAME = ".xeqm_sn_targets.json"

LOCAL_NAME = "LOCAL"

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,23}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,253}$")
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DIR_RE = re.compile(r"^[~/][A-Za-z0-9._/@-]{0,200}$")
SHELL_UNSAFE = ("'", '"', "`", "$", "\\", ";", "|", "&", "\n", "\r", "*", "?", "<", ">", "(", ")")


def default_path():
    return os.path.join(os.path.expanduser("~"), STATE_NAME)


def check_server(name, host, user, port=22, key_path=None, remote_dir="~/xeqm"):
    """Returns a list of problems with a server definition, empty when it is usable."""
    problems = []
    if not NAME_RE.match(str(name or "")):
        problems.append("A name up to 24 letters, numbers, spaces, . _ - (vps1, rack-2)")
    if not HOST_RE.match(str(host or "")):
        problems.append("A server address like 45.60.1.20 or vps.example.com")
    if not USER_RE.match(str(user or "")):
        problems.append("A login name like ubuntu or root")
    try:
        number = int(port)
        if not 1 <= number <= 65535:
            problems.append("Port must be between 1 and 65535")
    except (TypeError, ValueError):
        problems.append("Port must be a number")
    if key_path and not str(key_path).strip():
        problems.append("Private key path is empty")
    if not DIR_RE.match(str(remote_dir or "")):
        problems.append("Remote folder must be a plain path like ~/xeqm or /opt/xeqm")
    text = " ".join([str(name), str(host), str(user), str(remote_dir)])
    for character in SHELL_UNSAFE:
        if character in text:
            problems.append("Remove this character from the server details: " + repr(character))
            break
    return problems


def expand_key(key_path):
    if not key_path:
        return ""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(str(key_path))))


def build(config, require_key=True):
    """Turns one saved entry into a transport, or raises ValueError."""
    kind = str(config.get("kind", "ssh"))
    if kind == "local":
        return LocalTransport(config.get("name", "LOCAL"), color=config.get("color"))
    name = config.get("name") or config.get("host") or ""
    host = config.get("host") or ""
    user = config.get("user") or ""
    port = config.get("port", 22)
    key_path = expand_key(config.get("key_path"))
    remote_dir = config.get("remote_dir") or "~/xeqm"
    problems = check_server(name, host, user, port, key_path, remote_dir)
    if problems:
        raise ValueError("; ".join(problems))
    if require_key and key_path and not os.path.exists(key_path):
        raise ValueError("Private key not found: " + key_path)
    return SSHTransport(name, host, user, port=port, key_path=key_path or None,
                        remote_dir=remote_dir, color=config.get("color"))


def assign_colors(targets):
    """Gives every computer its own colour, so no two blocks look the same."""
    chosen = [entry.color for entry in targets
              if colors.normal(getattr(entry, "color", ""))]
    for entry in targets:
        saved = colors.normal(getattr(entry, "color", ""))
        if getattr(entry, "kind", "local") == "local":
            entry.color = saved or colors.LOCAL_COLOR
            continue
        if saved:
            entry.color = saved
            continue
        entry.color = colors.unused_color(chosen, seed=entry.identity or entry.name)
        chosen.append(entry.color)
    return targets


def color_of(target):
    """The colour a computer is drawn in, even if colours were never handed out."""
    saved = colors.normal(getattr(target, "color", ""))
    if saved:
        return saved
    if getattr(target, "kind", "local") == "local":
        return colors.LOCAL_COLOR
    return colors.SERVER_PALETTE[0]


def is_default_color(target):
    """True when this computer still wears the colour it was born with."""
    if getattr(target, "kind", "local") == "local":
        return colors.normal(getattr(target, "color", "")) in ("", colors.LOCAL_COLOR)
    return not colors.normal(getattr(target, "color", ""))


def to_config(transport):
    if getattr(transport, "kind", "") == "local":
        saved = {"kind": "local", "name": transport.name}
        if not is_default_color(transport):
            saved["color"] = transport.color
        return saved
    return transport.to_config()


def load(path=None):
    """The saved targets."""
    target_file = path or default_path()
    targets = [LocalTransport()]
    try:
        with open(target_file, encoding="utf-8") as handle:
            saved = json.load(handle)
    except FileNotFoundError:
        return targets
    except (OSError, ValueError) as exc:
        print("Could not read the saved servers (" + str(exc) + "), starting without them")
        return targets
    if not isinstance(saved, list):
        return targets
    seen = {"local"}
    for entry in saved:
        if not isinstance(entry, dict):
            continue
        try:
            transport = build(entry, require_key=False)
        except (ValueError, OSError) as exc:
            print("Skipped a saved server: " + str(exc))
            continue
        if getattr(transport, "kind", "") == "local":
            saved_color = colors.normal(getattr(transport, "color", ""))
            if saved_color:
                targets[0].color = saved_color
            continue
        if transport.name.lower() in seen:
            transport.name = transport.name + "-" + str(len(targets))
            seen.add(transport.name.lower())
        else:
            seen.add(transport.name.lower())
        targets.append(transport)
    return assign_colors(targets)


def save(targets, path=None):
    target_file = path or default_path()
    payload = []
    for transport in targets:
        if getattr(transport, "kind", "") == "local":
            if is_default_color(transport):
                continue
        payload.append(to_config(transport))
    try:
        if os.path.exists(target_file):
            with open(target_file, encoding="utf-8") as handle:
                previous = handle.read()
            with open(target_file + ".bak", "w", encoding="utf-8") as handle:
                handle.write(previous)
    except OSError:
        pass
    with open(target_file, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
    return target_file


def find(targets, name):
    """Looks a target up by its name, case insensitive."""
    wanted = str(name or "").strip().lower()
    for transport in targets:
        if str(transport.name).strip().lower() == wanted:
            return transport
    if wanted in ("", "local", "localhost", "this computer"):
        for transport in targets:
            if getattr(transport, "kind", "") == "local":
                return transport
    return None


def remove(targets, name):
    """Drops a server from the list."""
    transport = find(targets, name)
    if transport is None:
        return (targets, False)
    if getattr(transport, "kind", "") == "local":
        return (targets, False)
    transport.close_tunnel()
    rest = [entry for entry in targets if entry is not transport]
    return (rest, True)


def servers(targets):
    return [entry for entry in targets if getattr(entry, "kind", "") != "local"]


def close_all(targets):
    for transport in targets:
        try:
            transport.close_tunnel()
        except Exception:
            pass
