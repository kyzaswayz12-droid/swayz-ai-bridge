import unittest
from unittest.mock import Mock,patch
from agent.release_health import bridge_health

class HealthTests(unittest.TestCase):
    @patch("agent.release_health.http.client.HTTPConnection")
    def test_health_and_unsigned_rejection(self,conn):
        client=conn.return_value
        a=Mock(status=200);a.read.return_value=b'{"ok":true}'
        b=Mock(status=401);b.read.return_value=b'{}'
        client.getresponse.side_effect=[a,b]
        self.assertTrue(bridge_health())
        self.assertEqual(client.request.call_args_list[1].args[:2],("POST","/slack/events"))
        conn.assert_called_with("127.0.0.1",18080,timeout=3)

    @patch("agent.release_health.http.client.HTTPConnection")
    def test_reject_redirect(self,conn):
        response=conn.return_value.getresponse.return_value
        response.status=302
        response.read.return_value=b""
        self.assertFalse(bridge_health())

    @patch("agent.release_health.http.client.HTTPConnection")
    def test_reject_unsigned_acceptance(self,conn):
        a=Mock(status=200);a.read.return_value=b'{"ok":true}'
        conn.return_value.getresponse.side_effect=[a,a]
        self.assertFalse(bridge_health())

    @patch("agent.release_health.http.client.HTTPConnection")
    def test_connection_failure(self,conn):
        conn.return_value.request.side_effect=OSError()
        self.assertFalse(bridge_health())
