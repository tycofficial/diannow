"""Only an already verified request can begin loading the video libraries."""
import asyncio
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock,Mock,patch

from engine.access import encrypt
from engine.reserve import Reserve
from engine.session import Session


def fixture():
    return NS(halt=asyncio.Event(),guard=NS(mode="control",epoch=9),
              power=NS(active=False,parked=False),sessions={})


class Passive(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = fixture()
        self.spare = Reserve(self.host)
        self.process = NS(stdin=Mock(),returncode=None,wait=AsyncMock())
        self.start = AsyncMock(return_value=self.process)
        self.memory = Mock(return_value={"freeMB":1024})
        self.enterContext(patch("engine.reserve.launch",self.start))
        self.enterContext(patch("engine.reserve.memory_sample",self.memory))
        self.addAsyncCleanup(self.spare.close)

    async def test_boot_lock_low_memory_and_quiet(self):
        self.assertIsNone(self.spare.job)
        self.spare.start("unrecognized")
        self.host.guard.mode = "locked"
        self.spare.start("engine.worker")
        self.host.guard.mode = "control"
        self.host.power.active = True
        self.spare.start("engine.worker")
        self.host.power.active = False
        self.memory.return_value = {"freeMB":401}
        self.spare.start("engine.worker")
        await asyncio.sleep(0)
        self.start.assert_not_called()

    async def test_memory_must_recover_for_an_active_authenticated_viewer(self):
        self.host.sessions[1] = NS(can_send=lambda:True,selected="desktop",
                                    video=NS(accepted=3,worker_module="engine.worker"))
        self.memory.return_value = {"freeMB":590}
        self.spare.start("engine.worker")
        self.assertIsNone(self.spare.job)
        for clock,free in ((3,960),(7,991),(10,710),(13,1100),(19,1160)):
            self.memory.return_value = {"freeMB":free}
            self.spare.recover(clock)
            self.assertIsNone(self.spare.job)
        self.spare.recover(22)
        await asyncio.sleep(0)
        self.start.assert_awaited_once_with("engine.worker",True)
        self.process.stdin.write.assert_not_called()

    async def test_no_recovery_after_last_viewer_or_permission_loss(self):
        self.memory.return_value = {"freeMB":530}
        self.spare.start("engine.worker")
        self.memory.return_value = {"freeMB":1120}
        self.spare.recover(2)
        self.spare.recover(25)
        self.assertIsNone(self.spare.deferred)
        self.start.assert_not_called()
        self.memory.return_value = {"freeMB":590}
        self.spare.start("engine.worker")
        self.spare.discard()
        self.assertIsNone(self.spare.deferred)

    async def test_single_untouched_slot(self):
        self.spare.start("engine.worker")
        task = self.spare.job
        self.spare.start("engine.worker")
        await asyncio.sleep(0)
        self.start.assert_awaited_once_with("engine.worker",True)
        self.process.stdin.write.assert_not_called()
        self.assertIsNone(self.spare.take("tests.feed"))
        self.assertIs(self.spare.take("engine.worker"),self.process)
        self.assertIsNone(self.spare.take("engine.worker"))
        self.spare.discard()
        await task
        self.process.stdin.write.assert_called_once_with(b"Y")
        self.process.stdin.close.assert_not_called()

    async def test_claim_during_recovery_rearms_exactly_one_slot(self):
        self.host.sessions[1] = NS(can_send=lambda:True,selected="window",
                                    video=NS(accepted=41,worker_module="engine.worker"))
        self.spare.start("engine.worker")
        await asyncio.sleep(0)
        job = self.spare.job
        self.assertIs(self.spare.take("engine.worker"),self.process)
        await job
        self.assertIsNone(self.spare.entry)
        self.assertEqual(self.spare.deferred,"engine.worker")
        other=NS(stdin=Mock(),returncode=None,wait=AsyncMock())
        self.start.return_value=other
        self.spare.recover(2)
        self.spare.recover(11)
        self.spare.recover(14)
        await asyncio.sleep(0)
        self.assertEqual(self.start.await_count,2)
        self.assertIs(self.spare.entry[1],other)
        other.stdin.write.assert_not_called()

    async def test_cancel_while_starting(self):
        launched = asyncio.Event()
        async def slow(*_):
            await launched.wait()
            return self.process
        self.start.side_effect = slow
        self.spare.start("engine.worker")
        running = self.spare.job
        await asyncio.sleep(0)
        self.spare.discard()
        launched.set()
        await running
        self.assertIsNone(self.spare.take("engine.worker"))
        self.process.stdin.close.assert_called_once()
        self.process.stdin.write.assert_not_called()

    async def test_pressure_releases_unclaimed_slot(self):
        self.memory.side_effect = [{"freeMB":1050},{"freeMB":400}]
        self.spare.start("engine.worker")
        await self.spare.job
        self.process.stdin.close.assert_called_once()
        self.assertIsNone(self.spare.entry)

    async def test_broken_pipe_cannot_break_login(self):
        self.spare.start("engine.worker")
        running = self.spare.job
        await asyncio.sleep(0)
        self.process.stdin.write.side_effect = BrokenPipeError()
        self.assertIsNone(self.spare.take("engine.worker"))
        await running
        self.process.stdin.close.assert_called_once()


class Verified(IsolatedAsyncioTestCase):
    def create(self):
        h = fixture()
        h.store = NS(valid=Mock(return_value=True))
        s = NS(host=h,ended=False,transport_lost=False,authenticated=False,hidden=False,
               device="d-test",key=b"",epoch=9,pending_park=None,pc=NS(connectionState="new"),
               video=NS(preload=AsyncMock(),select=AsyncMock()),target=None,changing=False,want_video=False)
        s.preparing_login = lambda:Session.preparing_login(s)
        return s

    async def test_early_import_only_after_validation(self):
        s = self.create()
        s.device = "r-temporary"
        await Session.prime_login(s)
        s.host.store.valid.assert_not_called()
        s.device = "d-test"
        s.host.power.parked = True
        await Session.prime_login(s)
        s.host.power.parked = False
        s.host.store.valid.return_value = False
        await Session.prime_login(s)
        s.video.preload.assert_not_called()
        s.host.store.valid.return_value = True
        await Session.prime_login(s)
        s.video.preload.assert_awaited_once()
        s.video.select.assert_not_called()
        self.assertFalse(s.authenticated)
        self.assertIsNone(s.host.preparing)

    async def test_revocation_during_read(self):
        s = self.create()
        def revoke(*_):
            s.host.guard.epoch += 1
            return True
        s.host.store.valid.side_effect = revoke
        await Session.prime_login(s)
        s.video.preload.assert_not_called()

    def paired(self):
        s = self.create()
        s.device,s.key,s.page,s.peer_id = "d-"+"1"*32,b"a"*32,"2"*32,"pro-"+"3"*32
        s.host.store.host = "host"
        s.host.note = Mock()
        s.host.exchange = NS(incoming=AsyncMock())
        s.can_input = s.control = lambda:True
        return s

    def packet(self,s,page=None):
        ticket = "4"*32
        box = encrypt(s.key,dict(action="negotiate",page=page or s.page),"ask",
                      s.peer_id,s.host.store.host,s.device,ticket)
        return dict(type="OFFER",dst=s.host.store.host,payload=dict(
            connectionId="mc_"+ticket,metadata=dict(handle=s.device,box=box)))

    async def test_direct_offer_stays_with_paired_tab(self):
        s = self.paired()
        original = self.packet(s)
        altered = self.packet(s)
        altered["payload"]["metadata"]["handle"] = "d-"+"5"*32
        for bad in [None,dict(original,dst="other"),dict(original,src=s.peer_id),
                    self.packet(s,"f"*32),altered]:
            with self.assertRaises(PermissionError):
                await Session.rejoin(s,bad)
        s.can_input = lambda:False
        with self.assertRaises(PermissionError):
            await Session.rejoin(s,original)
        s.host.exchange.incoming.assert_not_awaited()

    async def test_direct_offer_runs_existing_exchange(self):
        s = self.paired()
        req = self.packet(s)
        answer = dict(connectionId=req["payload"]["connectionId"],type="media")
        s.host.exchange.incoming.return_value = dict(type="ANSWER",dst=s.peer_id,payload=answer)
        self.assertEqual(await Session.rejoin(s,req),answer)
        s.host.exchange.incoming.assert_awaited_once_with(dict(type="OFFER",src=s.peer_id,payload=req["payload"]))
        s.host.exchange.incoming.return_value["dst"] = "another"
        self.assertIsNone(await Session.rejoin(s,req))
        s.host.exchange.incoming.return_value["dst"] = s.peer_id
        s.control = lambda:False
        self.assertIsNone(await Session.rejoin(s,req))

    async def test_first_profile_never_changes_an_active_screen(self):
        s = self.create()
        s.current = lambda:True
        s.state = lambda:{"access":s.host.guard.mode}
        s.quality = AsyncMock()
        req = dict(op="state",initialProfile={"tier":"1080","hz":60})
        with patch("engine.session.identify"):
            self.assertTrue((await Session.command(s,req))["profileAccepted"])
            s.target = object()
            self.assertNotIn("profileAccepted",await Session.command(s,req))
            s.target = None
            s.host.guard.mode = "locked"
            self.assertNotIn("profileAccepted",await Session.command(s,req))
            s.host.guard.mode = "control"
            s.host.power.parked = True
            self.assertNotIn("profileAccepted",await Session.command(s,req))
        s.quality.assert_awaited_once_with(req["initialProfile"])
        s.video.select.assert_not_called()
