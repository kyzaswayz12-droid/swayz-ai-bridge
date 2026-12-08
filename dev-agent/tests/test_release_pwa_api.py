import unittest
from unittest.mock import Mock
from fastapi.testclient import TestClient
from agent.release_pwa_api import create_owner_api

class OwnerApiTests(unittest.TestCase):
    def setUp(self):
        self.origin="https://owner.example.com"
        self.factory=Mock()
        self.factory.return_value.options.return_value={"challenge":"fixture"}
        self.factory.return_value.finish.return_value={"state":"owner_enrolled_not_authorised","execution_authorised":False}
        self.client=TestClient(create_owner_api(origin=self.origin,enrollment_factory=self.factory,enabled=True))
    def post(self,path,data,origin=None):
        return self.client.post("/api/owner/enrollment/"+path,json=data,headers={"Origin":origin or self.origin})
    def test_options(self):
        r=self.post("options",{"setup_secret":"fixture"})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.factory.return_value.close.assert_called_once()
    def test_finish(self):
        r=self.post("finish",{"setup_secret":"fixture","credential":{}})
        self.assertEqual(r.status_code,200)
        self.assertFalse(r.json()["execution_authorised"])
    def test_cross_origin(self):
        self.assertEqual(self.post("options",{"setup_secret":"fixture"},"https://other.example.com").status_code,403)
        self.factory.assert_not_called()
    def test_disabled(self):
        client=TestClient(create_owner_api(origin=self.origin,enrollment_factory=self.factory))
        r=client.post("/api/owner/enrollment/options",json={"setup_secret":"fixture"},headers={"Origin":self.origin})
        self.assertEqual(r.status_code,403)
        self.factory.assert_not_called()
    def test_extra_fields(self):
        self.assertEqual(self.post("options",{"setup_secret":"fixture","install":True}).status_code,400)
    def test_no_install_route(self):
        self.assertEqual(self.client.post("/api/owner/install").status_code,404)
    def test_oversized(self):
        self.assertEqual(self.post("options",{"setup_secret":"x"*33000}).status_code,413)
