import unittest
from dataclasses import replace

from echo_api.access_setup import Context, SetupError
from echo_api.access_setup_providers import CreationApi, Grant


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.context = Context("a", "https://example.org/", "c", "1")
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
        self.assertEqual(self.api.metrika(self.context, grant, "Site"), "123")

    def test_ga4(self):
        grant = Grant(self.context, "secret", frozenset({"https://www.googleapis.com/auth/analytics.edit"}))
        self.assertEqual(self.api.ga4_property(self.context, grant, "12", "Site", "UTC", "USD"), "456")
        self.assertEqual(self.api.ga4_stream(self.context, grant, "456", "Site"), "G-ABC123")
        with self.assertRaises(SetupError):
            self.api.ga4_stream(self.context, grant, "../other", "Site")
