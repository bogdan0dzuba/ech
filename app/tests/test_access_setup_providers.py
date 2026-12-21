import unittest
from dataclasses import replace

from echo_api.access_setup import _SEAL, Context, Permit, Plan, SetupError
from echo_api.access_setup_providers import CreationApi, Grant


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.context = Context("a", "https://example.org/", "c", "1", (("name", "Site"),))
        self.calls = []

        def request(*args):
            self.calls.append(args)
            if "metrika" in args[1]:
                return {"counter": {"id": 123}}
            if args[1].endswith("properties"):
                return {"name": "properties/456"}
            return {"name": "properties/456/dataStreams/789", "webStreamData": {"measurementId": "G-ABC123"}}

        self.api = CreationApi(request)

    def test_scopes_and_project(self):
        grant = Grant(self.context, "secret", frozenset({"metrika:read"}))
        with self.assertRaises(SetupError):
            self.api.metrika(self.context, grant, "Site")
        grant = replace(grant, scopes=frozenset({"metrika:write"}))
        with self.assertRaises(SetupError):
            self.api.metrika(replace(self.context, client_id="b"), grant, "Site")
        self.assertEqual(self.calls, [])
        with self.assertRaises(SetupError):
            self.api.metrika(self.context, grant, "Site")
        permit = Permit(_SEAL, Plan(self.context, "metrika", ()), "create", None, 10**12)
        self.assertEqual(self.api.metrika(self.context, grant, "Site", permit), "123")
        self.assertEqual(self.calls[0][3]["counter"]["site2"], {"site": "example.org"})
        with self.assertRaises(SetupError):
            self.api.metrika(self.context, grant, "Site", permit)

    def test_ga4(self):
        grant = Grant(self.context, "secret", frozenset({"https://www.googleapis.com/auth/analytics.edit"}))
        prop = self.api.ga4_property_payload(self.context, grant, "12", "Site", "UTC", "USD")
        self.assertEqual(prop["parent"], "accounts/12")
        stream = self.api.ga4_stream_payload(self.context, grant, "456", "Site")
        self.assertEqual(stream["webStreamData"]["defaultUri"], self.context.site_url)
        with self.assertRaises(SetupError):
            self.api.ga4_stream_payload(self.context, grant, "../other", "Site")
        self.assertEqual(self.calls, [])
