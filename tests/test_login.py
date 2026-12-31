"""Normal interoperability and lifecycle tests using a temporary pairing store."""
import builtins
import hashlib
import json
import os
import secrets
import symtable
import tempfile
import unittest
from pathlib import Path

from engine.access import Vault,raw,wire,decrypt,encrypt,sign
from engine.host import Host
from engine.signal import Exchange
from engine.negotiation import split,combine
from tests.lab import ephemeral


class Imports(unittest.TestCase):
    def test_names(self):
        unknown = []
        for path in (Path(__file__).resolve().parents[1]/"engine").glob("*.py"):
            program = symtable.symtable(path.read_text(encoding="utf8"),str(path),"exec")
            names = set(dir(builtins))|{"__file__","__name__","__spec__","__package__"}
            for s in program.get_symbols():
                if s.is_assigned() or s.is_imported() or s.is_namespace():
                    names.add(s.get_name())
            todo = [program]
            while todo:
                scope = todo.pop()
                todo.extend(scope.get_children())
                unknown.extend((path.name,scope.get_name(),s.get_name()) for s in scope.get_symbols()
                               if s.is_global() and s.is_referenced() and s.get_name() not in names)
        self.assertEqual(unknown,[])


class Login(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.password = secrets.token_urlsafe(24)
        self.folder = Path(tmp.name)
        ephemeral(self.folder,self.password)
        self.store = Vault(self.folder)
        self.events = []
        self.offers = []

        self.offer = ('v=0\r\no=- 19 2 IN IP4 127.0.0.1\r\ns=unit\r\nt=0 0\r\n'
                      'a=fingerprint:sha-256 '+':'.join(['AB']*32)+'\r\na=ice-ufrag:unit\r\n'
                      'm=video 9 UDP/TLS/RTP/SAVPF 127\r\nc=IN IP4 0.0.0.0\r\n'
                      'a=candidate:11 1 udp 2113937151 127.0.0.1 4999 typ host\r\n'
                      'm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n'
                      'm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n')

        async def accepted(device,key,page,sdp,client):
            self.offers.append(page)
            self.assertEqual(client,self.client)
            self.assertEqual(sdp,self.offer)
            return sdp

        self.client = "pro-"+secrets.token_hex(16)
        self.exchange = Exchange(self.store,accepted,lambda *args:self.events.append(args))
        self.addAsyncCleanup(self.exchange.close)

    def message(self,name,key):
        rid = secrets.token_hex(16)
        route = self.client,self.store.host,name,rid
        public,private = split(self.offer)
        box = encrypt(key,dict(action="negotiate",page=secrets.token_hex(16),**private),"ask",*route)
        msg = dict(src=self.client,dst=self.store.host,type="OFFER",payload=dict(type="media",
                   connectionId="mc_"+rid,sdp=dict(type='offer',sdp=public),metadata=dict(v=121,handle=name,box=box)))
        return msg,route

    async def test_existing_pair(self):
        name,key = self.store.remember()
        key = raw(key)
        obj,route = self.message(name,key)
        self.assertNotIn("a=candidate:",obj["payload"]["sdp"]["sdp"])
        result = await self.exchange.incoming(obj)
        self.assertTrue(result)
        ack = result["payload"]
        self.assertEqual(ack["connectionId"],"mc_"+route[-1])
        self.assertEqual(ack["sdp"]["sdp"], self.offer)
        self.assertEqual(set(ack),{"type","sdp","connectionId"})
        self.assertEqual(await self.exchange.incoming(obj),result)
        self.assertEqual(len(self.offers),1)
        payload = await self.exchange.dispatch(self.client,name,key,dict(action="hello"))
        self.assertEqual(len(raw(payload["nonce"])),24)
        request = dict(action="connect",nonce=payload["nonce"])
        self.assertTrue((await self.exchange.dispatch(self.client,name,key,request))["accepted"])
        self.assertFalse(self.exchange.gate.consume(self.client,name,request))
        self.assertIn("error",await self.exchange.dispatch(self.client,name,key,request))

    async def test_description_must_match(self):
        name,key = self.store.remember()
        obj,_ = self.message(name,raw(key))
        obj["payload"]["sdp"]["sdp"] += "a=test-marker\r\n"
        self.assertIsNone(await self.exchange.incoming(obj))
        self.assertEqual(self.offers,[])

    async def test_candidate_boundaries(self):
        pub,private = split(self.offer)
        self.assertEqual(self.offer,combine(pub,private))
        with self.assertRaises(ValueError):
            combine(pub,dict(private,candidates=[[1,"a=candidate:address\r\nm=extra"]]))

    async def test_new_browser(self):
        name = "r-"+secrets.token_hex(16)
        reply = await self.exchange.dispatch(self.client,name,None,dict(action="hello"))
        self.assertEqual(len(raw(reply["salt"])),24)
        self.assertTrue(raw(reply["image"]).startswith(b"\x89PNG"))
        token = reply["nonce"]
        code = self.exchange.gate.openings[token].code
        derived = hashlib.pbkdf2_hmac("sha256",self.password.encode(),raw(reply["salt"]),reply["rounds"])
        client_key = sign(derived,"Client Key")
        stored = hashlib.sha256(client_key).digest()
        context = "|".join(("DiannowPro/1","login",self.store.host,self.client,name,token,code))
        proof = wire(bytes(x^y for x,y in zip(client_key,sign(stored,context))))
        response = await self.exchange.dispatch(self.client,name,None,dict(action="login",nonce=token,proof=proof,code=code))
        self.assertTrue(self.store.valid(response["handle"],raw(response["secret"])))
        self.assertEqual(len(list(self.store.pairs.glob("d-*"))),1)

    async def test_idle(self):
        service = Host(self.folder)
        self.assertFalse(service.loaded)
        self.assertEqual(service.snapshot()["videoWorkers"],0)
        self.assertFalse(service.layout.created)
        self.assertEqual(service.snapshot()["desktopSessions"],0)
        self.assertEqual(service.snapshot()['pendingLogin'],0)


if __name__=="__main__":
    unittest.main()
