"""Real gateway, background worker and Studio tests using isolated credentials."""
import json
import secrets
import time
from unittest import TestCase
from unittest.mock import patch

import agent_models
import keeper
import learn_store
import learn_worker
from memory import digest
from test_agent import until
from test_agent_pipeline import PROVIDERS, USAGE
import test_http_api
import test_learning_store as cases


class NetworkLearning(TestCase):
    setUp = test_http_api.TestNetwork.setUp

    def invitation(self, client, *, expired=False):
        invite = secrets.token_hex(32)
        actor = self.s.auth(client)
        with self.s.db(True) as db:
            db.execute("INSERT OR REPLACE INTO learn_invites VALUES(?,?,?,?,?,?,?)", (
                actor["id"], actor["project"], actor["user"], "codex", "Test host",
                digest(invite), int(time.time()) + (-120 if expired else 600)))
        return dict(invitation=invite, consent=True)

    def test_a_separate_installation_proof_is_needed_after_personal_consent(self):
        status = "/v1/learning/status"
        activate = "/v1/learning/activate"
        path = "/v1/learning"
        other = {"X-API-Key": self.s.issue("peer", "work", "Remote", "write", True, network=True)}
        payload = dict(event_id=secrets.token_hex(32), channel="codex", occurred_at=int(time.time()),
                       items=[dict(origin="user", snippet=cases.ACTIVE)])
        self.assertEqual(self.http.post(path, json=payload, headers={"X-API-Key": self.read}).status_code, 403)
        self.assertEqual(self.http.post(path, json=payload).status_code, 401)
        self.assertEqual(self.http.post("/v1/studio/learning", json={"op": "overview"}, headers=self.api).status_code, 404)
        self.assertFalse(self.http.get(status, headers=self.api).json()["enabled"])
        for key in ("user", "project", "client", "policy", "confidence", "channel_override"):
            response = self.http.post(path, json={**payload, key: "private"}, headers=self.api)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("private", response.text)
            self.assertNotIn(cases.ACTIVE, response.text)
        expired = self.invitation(self.private, expired=True)
        self.assertEqual(self.http.post(activate, json=expired, headers=self.api).status_code, 403)
        invite = self.invitation(self.private)
        for headers, consent in ((self.api, False), (other, True), (self.api, 1)):
            response = self.http.post(activate, json=dict(invite, consent=consent), headers=headers)
            self.assertIn(response.status_code, (403, 422))
            self.assertNotIn(invite["invitation"], response.text)
        self.assertEqual(self.http.post(activate, json=invite, headers=self.api).json(), {"enabled": True})
        self.assertEqual(self.http.post(activate, json=invite, headers=self.api).status_code, 403)
        proof = digest("recall-learning-v1:" + invite["invitation"])
        hdr = "X-Recall-Learning-Proof"
        for headers in (self.api, {**self.api, hdr: "0"*64}, {**other, hdr: proof}):
            self.assertFalse(self.http.get(status, headers=headers).json()["enabled"])
            self.assertEqual(self.http.post(path, json=payload, headers=headers).json()["status"], "disabled")
        installed = {**self.api, hdr: proof}
        view = self.http.get(status, headers=installed).json()
        self.assertTrue(view["enabled"] and view["verified"] and view["bound"])
        self.assertEqual(view["channel"], "codex")
        self.assertEqual(self.http.post(path, json=payload, headers=installed).json()["accepted"], 1)
        self.assertEqual(self.http.post(path, json=payload, headers=installed).json()["status"], "duplicate")
        one = until(lambda: self.s.search(self.s.auth(self.private), "海蓝服务"))
        self.assertIn("甲机", one[0]["body"])
        self.assertFalse(self.s.search(self.s.auth(other["X-API-Key"]), "海蓝服务"))
        device = "/v1/learning/device"
        denied = self.http.post(device, json={"enabled": False}, headers=self.api)
        self.assertEqual(denied.status_code, 403)
        for state in (False, True):
            r = self.http.post(device, json={"enabled": state}, headers=installed)
            self.assertEqual(r.json(), {"enabled": state})
            view = self.http.get(status, headers=installed).json()
            self.assertEqual((view["enabled"], view["paused"]), (state, not state))
        client_id = self.s.auth(self.private)["id"]
        with self.s.db(True) as db:
            learn_store.bind(db, ("work", "a"), client_id, False, "codex", "Test host")
        for state, expected in ((False, 200), (True, 403)):
            r = self.http.post(device, json={"enabled": state}, headers=installed)
            self.assertEqual(r.status_code, expected)
        with self.s.db(True) as db:
            dump = " ".join(str(tuple(row)) for row in db.execute("SELECT * FROM learn_events"))
            self.assertTrue(all(value not in dump for value in (proof, invite["invitation"], self.private)))
            db.execute("DELETE FROM network_grants WHERE client_id=(SELECT client FROM learn_installations)")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learn_installations").fetchone()[0], 0)
        self.assertEqual(self.http.get(status, headers=installed).status_code, 401)


class ScopedModels(TestCase):
    setUp = cases.LearningTests.setUp
    for method in ("setup_mode", "key", "overview", "enable", "change", "bind", "turn", "payload"):
        locals()[method] = getattr(cases.LearningTests, method)

    def test_quote_only_flash_is_optional_accounted_and_never_auto_publishes(self):
        with self.assertRaises(PermissionError):
            self.setup_mode(model="flash")
        self.queue.owner = "a"
        self.queue.providers = PROVIDERS
        self.enable()
        self.turn(cases.PROJECT, origin="assistant")
        self.assertFalse(learn_worker.batch(self.queue, True))
        self.setup_mode(model="flash")
        self.turn(cases.ACTIVE)
        self.assertFalse(learn_worker.batch(self.queue, True))
        self.assertEqual(self.overview()["usage"]["calls"], 0)
        text = "青墨项目的代码审查已完成。"
        row = self.turn(text, self.hermes, "assistant")
        self.assertEqual(row["status"], "queued")
        answer = agent_models.Reply(dict(useful=True, quote=text), USAGE, agent_models.VERSIONS["flash"][-1])
        with patch.object(agent_models, "complete", return_value=answer) as complete:
            self.assertTrue(learn_worker.batch(self.queue, True))
            self.assertEqual(complete.call_count, 1)
            self.assertEqual(complete.call_args.args[0], "flash")
            self.assertEqual(json.loads(complete.call_args.args[2]["text"]), {"candidate": text})
            self.assertFalse(learn_worker.batch(self.queue, True))
        view = self.overview()
        self.assertEqual(view["usage"], dict(calls=1, unknown=0, **USAGE))
        with self.store.db() as db:
            summary = keeper.report(db, ("test", "a"))["rows"][0]
        self.assertEqual((summary["goal"], summary["inputs"]), ("自动记忆", USAGE["input_tokens"]))
        self.assertIn("建议保留", view["items"][0]["reason"])
        self.assertEqual(view["items"][0]["status"], "pending")
        self.assertFalse(any("青墨项目" in n["body"] for n in self.store.search(self.hermes, "青墨项目")))
        other = self.key("Studio", user="other", access="studio")
        self.admin = other
        self.assertEqual(self.overview()["usage"]["calls"], 0)
        with self.assertRaises(PermissionError):
            self.setup_mode(model="flash")

    def test_model_failure_malformed_return_credential_rotation_and_revoked_consent(self):
        self.queue.providers = PROVIDERS
        self.enable(model="flash")
        calls = [
            RuntimeError("simulated secret failure"),
            agent_models.Reply({"useful": True, "quote": "invented"}, USAGE, agent_models.VERSIONS["flash"][0]),
            agent_models.Reply({"useful": False, "quote": ""}, USAGE, "other-model"),
        ]
        with patch.object(agent_models, "complete", side_effect=calls) as complete:
            for label in ("初夏", "海风", "兰花"):
                text = f"{label}项目的回归测试已通过。"
                queued = self.turn(text, self.hermes, "assistant")
                self.assertEqual(queued["status"], "queued")
                self.assertTrue(learn_worker.batch(self.queue, True))
                current = self.overview()["items"][0]
                self.assertEqual(current["status"], "pending")
                self.assertTrue(current["failure"])
                self.assertNotIn("invented", str(current))
                self.assertNotIn("secret failure", str(current))
                self.assertFalse(learn_worker.batch(self.queue, True))
            self.assertEqual(complete.call_count, 3)
            self.assertEqual(self.overview()["usage"]["unknown"], 1)
            self.turn(cases.PROJECT, self.hermes, "assistant")
            self.queue.providers = {}
            self.assertTrue(learn_worker.batch(self.queue, True))
            self.assertEqual(complete.call_count, 3)
            self.assertIn("配置已变化", self.overview()["items"][0]["failure"])
            self.queue.providers = PROVIDERS
            self.turn("琥珀项目的回归测试已通过。", self.hermes, "assistant")
            self.setup_mode(enabled=False)
            self.assertFalse(learn_worker.batch(self.queue, True))
            self.assertEqual(self.overview()["items"][0]["evidence"], "")
        self.assertEqual(self.store.search(self.codex, "回归"), [])

    def test_replay_duplicate_minimal_observations_and_quota(self):
        self.enable()
        now = int(time.time())
        with self.store.db(True) as db:
            db.execute("UPDATE learn_settings SET since=0")
            db.execute("UPDATE learn_clients SET since=0")
        text = "请用中文回答。"
        event = secrets.token_hex(32)
        for _ in range(2):
            self.turn(text, occurred_at=now - 10, event_id=event)
        self.assertEqual(self.overview()["total"], 1)
        self.assertEqual(self.overview()["items"][0]["body"], "")
        self.turn(text, occurred_at=now - 5)
        self.assertFalse(self.store.search(self.codex, "中文"))
        self.assertEqual(self.turn(text, occurred_at=now)["status"], "added")
        self.assertEqual(len(self.store.search(self.hermes, "中文")), 1)
        for _ in range(57):
            self.turn(cases.PIN, run=False)
        with self.assertRaises(learn_store.Full):
            self.turn(cases.PIN, run=False)
