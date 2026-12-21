# SPDX-License-Identifier: AGPL-3.0-only
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import os

from deploy.prepare import configuration
from knit.report.accounts import origin, budget


class Hosting(TestCase):
    def config(self, address, user="knit"):
        return configuration(Path("/srv/knit"), user, address, "owner@example.test", "mock-credential")

    def test_domain_and_ipv4(self):
        for addr, host in [("1.2.3.4", "1-2-3-4.sslip.io"), ("knit.example.org", "knit.example.org")]:
            files = self.config(addr)
            env = dict(row.split("=", 1) for row in files[".env"].splitlines())
            with patch.dict(os.environ,env):
                self.assertEqual(origin.public(),"https://"+host)
                self.assertFalse(origin.registration_open())
                self.assertEqual(budget.default(),30000)
            self.assertGreaterEqual(len(env["CHAINLIT_AUTH_SECRET"]),32)
            service = files["runs/knit.service"]
            caddy = files["runs/Caddyfile"]
            self.assertIn("User=knit", service)
            self.assertIn("--host 127.0.0.1 --port 8000 --headless", service)
            self.assertIn(host + " {", caddy)
            self.assertIn("reverse_proxy 127.0.0.1:8000", caddy)
            for value in (env["KNIT_API_KEY"], env["CHAINLIT_AUTH_SECRET"]):
                self.assertNotIn(value,service+caddy)

    def test_reject_invalid_sites(self):
        for address in ("127.0.0.1","192.168.5.6","0.0.0.0","https://example.test","site.test\nimport other"):
            with self.assertRaises(ValueError):
                self.config(address)
        with self.assertRaises(ValueError):
            self.config("knit.example.test","root")
