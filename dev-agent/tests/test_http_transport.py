import json
import unittest
from unittest.mock import Mock
from urllib.error import URLError
from agent.http_transport import provider_transport

class Response:
    def __init__(self,data): self.data=data
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def read(self,n):
        assert n==1024*1024+1
        return self.data

class Opener:
    def __init__(self,response=b'{"ok":true}'):
        self.response=response
        self.calls=[]
    def open(self,request,timeout):
        self.calls.append((request,timeout))
        return Response(self.response)

class TransportTests(unittest.TestCase):
    def test_openai_endpoint_and_auth(self):
        opener=Opener()
        body=provider_transport("openai",{"model":"test"},"dummy",opener=opener)
        self.assertEqual(body,b'{"ok":true}')
        request,timeout=opener.calls[0]
        self.assertEqual(request.full_url,"https://api.openai.com/v1/responses")
        self.assertEqual(request.get_header("Authorization"),"Bearer dummy")
        self.assertEqual(timeout,60)

    def test_anthropic_endpoint(self):
        opener=Opener()
        provider_transport("anthropic",{"model":"test"},"dummy",opener=opener)
        req,timeout=opener.calls[0]
        self.assertEqual(timeout,60)
        self.assertEqual(req.full_url,"https://api.anthropic.com/v1/messages")
        self.assertEqual(req.get_header("X-api-key"),"dummy")

    def test_unknown_provider_rejected(self):
        with self.assertRaises(ValueError):
            provider_transport("arbitrary",{},"dummy",opener=Opener())

    def test_response_limit(self):
        with self.assertRaises(ValueError):
            provider_transport("openai",{},"dummy",opener=Opener(b"x"*(1024*1024+1)))

    def test_header_injection_rejected(self):
        with self.assertRaises(ValueError):
            provider_transport("openai",{},"bad\nkey",opener=Opener())

    def test_timeout_and_network_errors_are_sanitized_without_retry(self):
        for provider in ("openai", "anthropic"):
            for error, label in ((TimeoutError("private"), "timeout"),
                                 (URLError(TimeoutError("private")), "timeout"),
                                 (URLError("private"), "network error")):
                with self.subTest(provider=provider, label=label):
                    opener=Mock()
                    opener.open.side_effect=error
                    with self.assertRaises(RuntimeError) as exc:
                        provider_transport(provider, {}, "dummy", opener=opener)
                    self.assertEqual(str(exc.exception), f"Provider {label} ({provider})")
                    opener.open.assert_called_once()
    def test_read_timeout_is_not_retried(self):
        opener=Mock()
        opener.open.return_value.__enter__ = Mock(return_value=Mock(read=Mock(side_effect=TimeoutError("private"))))
        opener.open.return_value.__exit__ = Mock(return_value=False)
        with self.assertRaisesRegex(RuntimeError, r"^Provider timeout \(openai\)$"):
            provider_transport("openai", {}, "dummy", opener=opener)
        opener.open.assert_called_once()
    def test_timeout_bound(self):
        for timeout in (0, 61, True, float("inf"), float("nan")):
            opener=Mock()
            with self.assertRaises(ValueError):
                provider_transport("openai", {}, "dummy", opener=opener, timeout=timeout)
            opener.open.assert_not_called()
