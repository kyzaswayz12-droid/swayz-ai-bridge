import json
import unittest
from agent.providers import (openai_response,anthropic_response,
    prepare_openai_request,prepare_anthropic_request)

class ProviderTests(unittest.TestCase):
    def test_openai_parsing(self):
        body={"output":[{"content":[{"type":"output_text","text":"Reviewed"}]}],
              "usage":{"input_tokens":12,"output_tokens":5}}
        result=openai_response(json.dumps(body).encode())
        self.assertEqual((result.text,result.input_tokens,result.output_tokens),("Reviewed",12,5))

    def test_anthropic_parsing(self):
        body={"content":[{"type":"text","text":"Approved"}],
              "usage":{"input_tokens":10,"output_tokens":3}}
        result=anthropic_response(json.dumps(body).encode())
        self.assertEqual(result.text,"Approved")

    def test_malformed_usage_rejected(self):
        with self.assertRaises(ValueError):
            openai_response(b'{"output":[{"content":[{"type":"output_text","text":"hi"}]}],"usage":{"input_tokens":-1,"output_tokens":2}}')
        with self.assertRaises(ValueError):
            anthropic_response(b'{"content":[{"type":"text","text":"hi"}],"usage":{}}')

    def test_request_limits(self):
        self.assertFalse(prepare_openai_request("model","review","task")["store"])
        self.assertEqual(prepare_anthropic_request("model","review","task")["max_tokens"],1500)
        with self.assertRaises(ValueError):
            prepare_openai_request("model","review","task",max_output_tokens=999999)

    def test_strict_proposal_wire_format(self):
        p=prepare_openai_request("gpt-5-mini","instruction","task",
                                 max_output_tokens=3072,structured_proposal=True)
        fmt=p["text"]["format"]
        self.assertEqual(fmt["type"],"json_schema")
        self.assertIs(fmt["strict"],True)
        schema=fmt["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]),{"base_sha","branch","changes","proposal_sha256"})
        item=schema["properties"]["changes"]["items"]
        self.assertFalse(item["additionalProperties"])
        self.assertEqual(set(item["required"]),{"path","content"})
        self.assertEqual(set(item["properties"]),{"path","content"})
        self.assertEqual(p["max_output_tokens"],3072)
        self.assertEqual(p["reasoning"],{"effort":"low"})
        self.assertFalse(p["store"])
        self.assertNotIn("text",prepare_openai_request("model","instruction","task"))

    def test_structured_overhead_is_bounded(self):
        with self.assertRaisesRegex(ValueError,"planning allowance"):
            prepare_openai_request("gpt-5-mini","x"*2048,"task",structured_proposal=True)

    def test_incomplete_and_refused_openai_outputs_are_rejected(self):
        good={"status":"completed","output":[{"content":[{"type":"output_text","text":"{}"}]}],
              "usage":{"input_tokens":172,"output_tokens":1350}}
        for status in ("incomplete","failed","cancelled","in_progress",None):
            with self.subTest(status=status):
                with self.assertRaisesRegex(ValueError,"Incomplete OpenAI response"):
                    openai_response(json.dumps(dict(good,status=status)).encode())
        good["output"][0]["content"].append({"type":"refusal","refusal":"private"})
        with self.assertRaisesRegex(ValueError,"refused proposal"):
            openai_response(json.dumps(good).encode())
