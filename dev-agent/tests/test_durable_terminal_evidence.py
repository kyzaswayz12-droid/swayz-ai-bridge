import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.executor_terminal_evidence import sign_terminal
from agent.durable_terminal_evidence import persist_terminal, read_terminal, _check_directory


class DurableTerminalEvidenceTests(unittest.TestCase):
    def test_write_once_and_verified_readback(self):
        key=b"k"*32
        identity={"job_id":"slack-"+"a"*24,"manifest_sha256":"b"*64,
                  "commit_sha":"c"*40,"image_digest":"sha256:"+"d"*64,
                  "request_sha256":"e"*64}
        envelope=sign_terminal({**identity,"state":"failed","cleanup_verified":True,
                                "docker_executed":True},key)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory).resolve()
            # CI runs unprivileged. Substitute only the ownership boundary;
            # the real filesystem publication, signatures and replay checks run.
            with patch("agent.durable_terminal_evidence._check_directory",return_value=path):
                result=persist_terminal(path,envelope,key,**identity)
                self.assertFalse(result["correction_authorised"])
                file=path/(identity["job_id"]+".terminal.json")
                self.assertEqual(file.stat().st_mode & 0o777,0o600)
                before=file.read_bytes()
                with self.assertRaises(FileExistsError):
                    persist_terminal(path,envelope,key,**identity)
                self.assertEqual(file.read_bytes(),before)
                self.assertEqual(len(list(path.iterdir())),1)
                # Mock only the root-owner check on CI's actual regular file.
                import os
                from types import SimpleNamespace
                info=file.stat()
                with patch("agent.durable_terminal_evidence.os.fstat",
                           return_value=SimpleNamespace(st_uid=0,st_mode=info.st_mode,st_size=info.st_size)):
                    self.assertEqual(read_terminal(path,key,**identity),result)
                    with self.assertRaises(PermissionError):
                        read_terminal(path,b"x"*32,**identity)
                    file.write_text(json.dumps({**envelope,"document":{**envelope["document"],"state":"passed"}}))
                    with self.assertRaises(PermissionError):
                        read_terminal(path,key,**identity)
                    file.unlink()
                    file.symlink_to(path/"missing")
                    with self.assertRaises(OSError):
                        read_terminal(path,key,**identity)

    def test_relative_directory_rejected(self):
        with self.assertRaises(PermissionError):
            _check_directory(Path("relative"))
