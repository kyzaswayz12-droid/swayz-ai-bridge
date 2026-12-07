import unittest
from unittest.mock import patch
from agent.release_listener import listener_inode,listener_owner
HEADER="header\n"
def row(local,inode="123"):
    return "0: "+local+" 00000000:0000 0A 0:0 0:0 0 1001 0 "+inode+"\n"
class ListenerTests(unittest.TestCase):
    def test_exact(self):
        self.assertEqual(listener_inode(HEADER+row("0100007F:46A0"),HEADER,"127.0.0.1",18080),"123")
    def test_wildcard(self):
        with self.assertRaises(PermissionError):
            listener_inode(HEADER+row("00000000:46A0"),HEADER,"127.0.0.1",18080)
    def test_duplicate(self):
        with self.assertRaises(PermissionError):
            listener_inode(HEADER+row("0100007F:46A0")*2,HEADER,"127.0.0.1",18080)
    def test_ipv6(self):
        with self.assertRaises(PermissionError):
            listener_inode(HEADER+row("0100007F:46A0"),HEADER+row("0"*32+":46A0"),"127.0.0.1",18080)
    @patch("agent.release_listener.os.geteuid",return_value=0)
    @patch("agent.release_listener.os.readlink",return_value="net:[1]")
    @patch("agent.release_listener.proc_identity",return_value=(1,1001,"group","cwd","exe"))
    @patch("agent.release_listener.read_table")
    @patch("agent.release_listener.socket_fds",return_value={"123"})
    def test_owner(self,fds,table,identity,link,uid):
        table.side_effect=[HEADER+row("0100007F:46A0"),HEADER]*2
        self.assertTrue(listener_owner("slack-bridge",42))
    @patch("agent.release_listener.os.geteuid",return_value=0)
    @patch("agent.release_listener.os.readlink",return_value="net:[1]")
    @patch("agent.release_listener.proc_identity",return_value=(1,1001,"group","cwd","exe"))
    @patch("agent.release_listener.read_table")
    @patch("agent.release_listener.socket_fds",return_value={"999"})
    def test_wrong_owner(self,fds,table,identity,link,uid):
        table.side_effect=[HEADER+row("0100007F:46A0"),HEADER]
        self.assertFalse(listener_owner("slack-bridge",42))
