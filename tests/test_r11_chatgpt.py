"""Only synthetic identities and individual excerpts. No external source."""
from dataclasses import replace
import tempfile
from pathlib import Path
from unittest import TestCase

from adapters.r10_sources import Refused
from adapters.r11_chatgpt import Grant, Identity


class CurrentTurn(TestCase):
    def test_scope_consent_checkpoint_and_revocation(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        identity = Identity("sample-owner", "test-space", "sample-account", "feed")
        current = lambda: identity
        with self.assertRaises(Refused):
            Grant.enable(state, current=current, head=42, confirmed=False)
        self.assertEqual(list(state.iterdir()), [])
        grant = Grant.enable(state, current=current, head=42, confirmed=True)
        submit = dict(current=current, sequence=43, excerpt="合成许可片段", confirmed=True)
        for change in (dict(confirmed=False), dict(sequence=42), dict(sequence=44),
                       dict(excerpt=["历史消息"]), dict(current=lambda: None),
                       dict(current=lambda: replace(identity, workspace="different")),
                       dict(current=lambda: replace(identity, account="different")),
                       dict(current=lambda: replace(identity, stream="other"))):
            with self.assertRaises(Refused):
                grant.accept(**(submit | change))
        self.assertEqual(grant.cursor(current=current), 42)
        self.assertEqual(grant.accept(**submit), dict(status="recorded", cursor=43))
        resumed = Grant(state, grant.source, grant.epoch)
        self.assertEqual(resumed.accept(**submit), dict(status="duplicate", cursor=43))
        self.assertEqual(resumed.revoke(confirmed=True), dict(status="revoked"))
        fresh = Grant.enable(state, current=current, head=60, confirmed=True)
        with self.assertRaises(Refused):
            grant.accept(**(submit | dict(sequence=61)))
        with self.assertRaises(Refused):
            grant.revoke(confirmed=True)
        self.assertEqual(fresh.cursor(current=current), 60)
        self.assertEqual(fresh.accept(**(submit | dict(sequence=61)))["cursor"], 61)
        self.assertNotIn(grant.epoch, repr(grant))

    def test_receive_rechecks_route_and_refuses_gaps(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        identity = Identity("owner", "space", "account", "stream")
        current = lambda: identity
        grant = Grant.enable(state, current=current, head=8, confirmed=True)
        event = dict(identity=identity, sequence=9, excerpt="合成片段", confirmed=True)
        for change in (dict(identity=replace(identity, account="other")), dict(sequence=10),
                       dict(confirmed=False)):
            with self.assertRaises(Refused):
                grant.receive_next(current=current, fetch=lambda **kw: event | change)
        identities = iter([identity, replace(identity, stream="changed")])
        with self.assertRaises(Refused):
            grant.receive_next(current=lambda: next(identities), fetch=lambda **kw: event)

        def fetch(**request):
            self.assertEqual(request, dict(source=identity.source(), after=8, limit=1))
            return event

        self.assertEqual(grant.receive_next(current=current, fetch=fetch)["cursor"], 9)
        self.assertEqual(grant.receive_next(current=current, fetch=lambda **kw: None),
                         dict(status="idle", cursor=9))
