import ipaddress
import json
import shlex
import requests
from decimal import Decimal, InvalidOperation

RPC_TIMEOUT = 10
STATUS_TIMEOUT = 3


class Network:
    @staticmethod
    def rpc_call(port, method, params=None, timeout=RPC_TIMEOUT):
        """Executes a safe JSON-RPC POST call to the node."""
        try:
            r = requests.post(
                f"http://127.0.0.1:{port}/json_rpc",
                json={"jsonrpc": "2.0", "id": "0", "method": method, "params": params or {}},
                timeout=timeout
            )
            r.raise_for_status()
            payload = r.json()

            if not isinstance(payload, dict):
                return {"error": "Unexpected JSON response"}

            if "error" in payload:
                err = payload["error"]
                if isinstance(err, dict):
                    return {"error": err.get("message", str(err))}
                return {"error": str(err)}

            return payload.get("result", {})
        except Exception as e:
            return {"error": str(e)}
        
    @staticmethod
    def rpc_call_through(transport, port, method, params=None, timeout=30):
        """The same question, asked on the machine where the node runs."""
        body = json.dumps({"jsonrpc": "2.0", "id": "0", "method": method,
                           "params": params or {}})
        command = ("curl -s --max-time 8 http://127.0.0.1:%d/json_rpc"
                   " -H 'Content-Type: application/json' -d %s"
                   % (int(port), shlex.quote(body)))
        try:
            res = transport.shell(command, timeout=timeout)
        except Exception as exc:
            return {"error": str(exc)}
        if res is None:
            return {"error": "no answer from " + str(getattr(transport, "short", "the server"))}
        text = getattr(res, "stdout", "") or ""
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        text = text.strip()
        if not text:
            return {"error": str(getattr(res, "stderr", "") or "the node did not answer")
                    .strip()[:200] or "the node did not answer"}
        try:
            payload = json.loads(text)
        except ValueError:
            return {"error": "Unexpected answer from the server: " + text[:160]}
        if not isinstance(payload, dict):
            return {"error": "Unexpected JSON response"}
        if "error" in payload:
            err = payload["error"]
            return {"error": err.get("message", str(err)) if isinstance(err, dict)
                    else str(err)}
        return payload.get("result", {})

    @staticmethod
    def get_info(rpc_port, timeout=STATUS_TIMEOUT):
        """Fetches node info using the generic rpc_call method."""
        return Network.rpc_call(rpc_port, "get_info", timeout=timeout)

    @staticmethod
    def get_public_ip():
        """Fetches the current public IP address from external services with a short timeout."""
        providers = [
            "https://api.ipify.org",
            "https://icanhazip.com",
            "https://v4.ident.me"
        ]
        for url in providers:
            try:
                response = requests.get(url, timeout=3)
                text = response.text.strip()
                if response.status_code == 200 and text:
                    addr = ipaddress.ip_address(text)
                    if addr.version == 4:
                        return str(addr)
            except (requests.RequestException, ValueError):
                continue
        return "Unknown"

    @staticmethod
    def get_registration_cmd(selected_indices, amount, wallet, nodes=None):
        """Generates staking registration commands for the selected service nodes."""
        wallet = wallet.strip()
        if not wallet.startswith("XEQM"):
            return ["Error: Wallet address must start with XEQM"]
        
        try:
            atomic = int(Decimal(str(amount).strip().replace(",", ".")) * Decimal("1000000000"))
        except (InvalidOperation, TypeError, ValueError, OverflowError):
            return ["Error: Invalid amount format"]
        if atomic <= 0:
            return ["Error: Amount must be positive"]

        if nodes is None:
            nodes = [(i, None) for i in selected_indices]

        results = []
        asked = set()
        refused = False
        for i, transport in nodes:
            machine = getattr(transport, "identity", "LOCAL")
            if (machine, i) in asked:
                continue
            asked.add((machine, i))
            idx = i + 1
            rpc_port = 9231 + ((idx - 1) * 10) 
            remote = getattr(transport, "kind", "local") != "local"
            where = " on " + str(getattr(transport, "short", "server")) if remote else ""
            params = {
                "operator_cut": "10.0",
                "contributor_addresses": [wallet],
                "contributor_amounts": [atomic],
                "staking_requirement": 200000000000000
            }
            
            if remote:
                res = Network.rpc_call_through(transport, rpc_port,
                                               "get_service_node_registration_cmd",
                                               params)
            else:
                res = Network.rpc_call(rpc_port, "get_service_node_registration_cmd",
                                       params)
            
            if isinstance(res, dict) and "error" in res:
                message = str(res["error"])
                if "registration command" in message.lower():
                    refused = True
                results.append(f"SN{idx:02d}{where} Error: {message}")
            elif isinstance(res, dict) and "registration_cmd" in res:
                results.append(f"SN{idx:02d}{where}: {res['registration_cmd']}")
            else:
                results.append(f"SN{idx:02d}{where} Error: Node returned an"
                               " unexpected or empty response.")

        if refused:
            results.append(
                "The node refused it. Most often the wallet address: it must be the"
                " full XEQM address of the wallet that will stake (about 95 characters,"
                " copied without spaces). Also check the stake matches the staking"
                " requirement of this network, and that the node is fully synced.")
        return results
