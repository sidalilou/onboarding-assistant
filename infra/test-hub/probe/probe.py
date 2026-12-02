"""Sonde réseau (TEST) exécutée dans le sous-réseau Container Apps du spoke, comme le serveur MCP.

Pour chaque cible de NETPROBE_TARGETS (JSON) : résolution DNS, puis requête HTTPS (certificat vérifié),
éventuellement authentifiée par l'identité managée de la tâche (`auth` = ressource du jeton) avec un corps JSON.
Attendus : `private` (IP privées + réponse HTTP), `private-ok` (IP privées + 200), `allowed` (réponse HTTP),
`denied` (aucune réponse HTTP : refus du pare-feu). Une ligne JSON par cible, préfixée NETPROBE, et un résumé
final. Bibliothèque standard seule.
"""

import ipaddress
import json
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request


def resolve(host):
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})
    except socket.gaierror as exc:
        return f"dns_error:{exc.errno}"


def managed_identity_token(resource):
    """Jeton de l'identité managée de la tâche (point de terminaison local de Container Apps)."""
    query = urllib.parse.urlencode({"resource": resource, "api-version": "2019-08-01",
                                    "client_id": os.environ.get("AZURE_CLIENT_ID", "")})
    request = urllib.request.Request(f"{os.environ['IDENTITY_ENDPOINT']}?{query}",
                                     headers={"X-IDENTITY-HEADER": os.environ["IDENTITY_HEADER"]})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["access_token"]


def fetch(target):
    headers = {"User-Agent": "poc-onb-netprobe", **target.get("headers", {})}
    data = None
    if "body" in target:
        data = json.dumps(target["body"]).encode()
        headers["Content-Type"] = "application/json"
    try:
        if target.get("auth"):
            headers["Authorization"] = "Bearer " + managed_identity_token(target["auth"])
        request = urllib.request.Request(target["url"], data=data, headers=headers, method=target.get("method"))
        with urllib.request.urlopen(request, timeout=target.get("timeout", 15),
                                    context=ssl.create_default_context()) as response:
            return response.status, None, response.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, None, exc.read(600).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}:{str(getattr(exc, 'reason', exc))[:120]}", ""


def main():
    targets = json.loads(os.environ.get("NETPROBE_TARGETS", "[]"))
    results = []
    for target in targets:
        host = urllib.parse.urlparse(target["url"]).hostname
        ips = resolve(host)
        private = isinstance(ips, list) and bool(ips) and all(ipaddress.ip_address(ip).is_private for ip in ips)
        status, error, body = fetch(target)
        expect = target.get("expect", "allowed")
        if expect == "private":
            ok = private and status is not None
        elif expect == "private-ok":
            ok = private and status == 200
        elif expect == "denied":
            ok = status is None
        else:
            ok = status is not None
        if ok and target.get("contains"):
            ok = target["contains"] in body
        row = {"name": target["name"], "host": host, "ips": ips, "private": private, "status": status,
               "error": error, "expect": expect, "pass": ok}
        if target.get("show"):
            row["body"] = body[:1500]
        results.append(row)
        print("NETPROBE " + json.dumps(row), flush=True)
    summary = {"passed": sum(r["pass"] for r in results), "total": len(results)}
    print("NETPROBE_SUMMARY " + json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
