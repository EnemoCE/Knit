# SPDX-License-Identifier: AGPL-3.0-only
"""Read public text pages, checking every hop and connecting to a pinned IP."""
import asyncio
from datetime import date
from html.parser import HTMLParser
import ipaddress
import os
import socket
from urllib.parse import urljoin

import httpx
import psutil

from ..papers import QueryError

MAX_BYTES = 3 * 1024 * 1024
TIMEOUT = 20
USER_AGENT = "DocumentReader/1.0"


def check_remote():
    if os.getenv("KNIT_ALLOW_REMOTE") != "1":
        raise QueryError("Внешний поиск отключён.")


def target(url, domain=None):
    if not isinstance(url, str) or any(c.isspace() or c in "\\\x00" for c in url):
        raise QueryError("Некорректный адрес.")
    try:
        u = httpx.URL(url)
    except (httpx.InvalidURL, ValueError):
        raise QueryError("Некорректный адрес.") from None
    host = u.raw_host.decode("ascii").rstrip(".")
    if (u.scheme not in ("https", "http") or not host or u.userinfo or "%" in host
            or host == "localhost" or host.endswith((".localhost", ".local", ".internal"))):
        raise QueryError("Нужен открытый адрес HTTP или HTTPS без авторизации.")
    if domain and not (host == domain or host.endswith("." + domain)):
        raise QueryError("Адрес вне разрешённого сайта.")
    return u


def public(ip):
    # Reject IPv6 tunnels and translation prefixes too, even on older Python.
    if ip.version == 4 and ip in ipaddress.ip_network("192.88.99.0/24"):
        return False
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local
                            or ip in ipaddress.ip_network("64:ff9b::/96")
                            or ip in ipaddress.ip_network("64:ff9b:1::/48")):
        return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def pinned(u):
    records = await asyncio.get_running_loop().getaddrinfo(
        u.raw_host.decode("ascii"), u.port or (443 if u.scheme == "https" else 80),
        type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(record[4][0]) for record in records]
    local = {ipaddress.ip_address(a.address.split("%")[0])
             for group in psutil.net_if_addrs().values() for a in group
             if a.family in (socket.AF_INET, socket.AF_INET6)}
    if not ips or any(not public(ip) or ip in local for ip in ips):
        raise QueryError("Доступ к локальному или служебному адресу запрещён.")
    return u.copy_with(host=str(min(ips, key=lambda ip: ip.version)))


async def fetch(url, domain=None):
    check_remote()
    async with asyncio.timeout(TIMEOUT):
        for _ in range(6):
            u = target(url, domain)
            address = await pinned(u)
            # New pool per hop: neither cookies nor unrelated TLS sessions cross hosts.
            headers = {"Host": u.netloc.decode("ascii"), "User-Agent": USER_AGENT,
                       "Accept-Encoding": "identity"}
            async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT) as client:
                async with client.stream("GET", address, headers=headers, follow_redirects=False,
                                         extensions={"sni_hostname": u.raw_host.decode("ascii")}) as r:
                    if r.is_redirect and "location" in r.headers:
                        url = urljoin(str(u), r.headers["location"])
                        continue
                    r.raise_for_status()
                    if r.headers.get("content-encoding", "identity").lower() != "identity":
                        raise QueryError("Сайт прислал сжатые данные вместо текста.")
                    if int(r.headers.get("content-length", 0)) > MAX_BYTES:
                        raise QueryError("Страница слишком велика.")
                    body = bytearray()
                    async for chunk in r.aiter_raw():
                        if len(body) + len(chunk) > MAX_BYTES:
                            raise QueryError("Страница слишком велика.")
                        body.extend(chunk)
                    return str(u), httpx.Response(200, headers={"content-type": r.headers.get("content-type", "")},
                                                  content=bytes(body))
    raise QueryError("Слишком много перенаправлений.")


class Page(HTMLParser):
    skip = {"script", "style", "noscript", "iframe", "template", "svg", "nav", "footer"}
    blocks = {"p", "br", "li", "tr", "h1", "h2", "h3", "h4", "aside", "section", "div", "pre"}

    def __init__(self):
        super().__init__()
        self.title, self.parts = [], []
        self.hidden = None
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in self.skip:
            self.hidden = tag
        elif tag == "title":
            self.in_title = True
        elif tag in self.blocks:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        elif tag == "title":
            self.in_title = False
        elif not self.hidden and tag in self.blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            (self.title if self.in_title else self.parts).append(data.replace("\n", " "))


async def read_page(url, domain=None):
    final, response = await fetch(url, domain)
    kind = response.headers["content-type"].split(";")[0].strip().lower()
    title = ""
    if kind in ("text/html", "application/xhtml+xml"):
        page = Page()
        page.feed(response.text)
        page.close()
        title = " ".join("".join(page.title).split())
        lines = (" ".join(line.split()) for line in "".join(page.parts).splitlines())
        body = "\n\n".join(line for line in lines if line)
    elif kind == "text/plain":
        body = response.text.strip()
    else:
        raise QueryError("Открываются только текстовые и HTML-страницы.")
    if not body:
        raise QueryError("На странице нет доступного текста.")
    return dict(url=final, title=title or final, journal=httpx.URL(final).host,
                accessed=date.today().isoformat(), body=body, full=True)
