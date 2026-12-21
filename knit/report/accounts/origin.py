# SPDX-License-Identifier: AGPL-3.0-only
"""One configured HTTPS site in addition to loopback. Never derive it from proxy headers."""
from ipaddress import ip_address
import os
import re
from urllib.parse import urlsplit

_LOCAL = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def public():
    value = os.getenv("KNIT_PUBLIC_ORIGIN", "").lower()
    if not value:
        return ""
    if not re.fullmatch(rf"https://{_LABEL}(?:\.{_LABEL})*(?::[0-9]{{1,5}})?/?", value):
        raise ValueError("KNIT_PUBLIC_ORIGIN должен быть HTTPS-адресом без пути")
    site = urlsplit(value)
    if site.port == 0 or os.getenv("KNIT_AUTH") != "1":
        raise ValueError("Для KNIT_PUBLIC_ORIGIN нужен KNIT_AUTH=1 и действительный порт")
    return "https://" + site.hostname + (f":{site.port}" if site.port not in (443, None) else "")


def registration_open():
    default = "invite" if public() else "open"
    mode = os.getenv("KNIT_REGISTRATION", default)
    if mode not in ("open", "invite"):
        raise ValueError("KNIT_REGISTRATION должен быть open или invite")
    return mode == "open"


def expected(connection):
    hosts = connection.headers.getlist("host")
    if len(hosts) != 1 or len(connection.headers.getlist("origin")) > 1:
        return None
    host = hosts[0].lower()
    site = public()
    if site and host == site.removeprefix("https://"):
        return site
    if _LOCAL.fullmatch(host):
        secure = connection.scope["scheme"] in ("https", "wss")
        return ("https://" if secure else "http://") + host
    return None


def client_address(request):
    peer = request.client.host if request.client else "local"
    if public() and peer in ("127.0.0.1", "::1"):
        # The single local reverse proxy supplies the last hop.
        values = request.headers.getlist("x-forwarded-for")
        if values:
            try:
                return str(ip_address(values[-1].split(",")[-1].strip()))
            except ValueError:
                pass
    return peer
