"""Gwen remembers recordings: ingest, recall, talk (split from ``test_acceptance_ingest.py``)."""

from __future__ import annotations

import http.client
import json
from typing import Any

from embodiment import memory as mem
from embodiment import vectors
from embodiment.http import access
from embodiment.http import guard as guard_module
from embodiment.http import server as server_module
from tests import _acceptance_ingest_support as _support
from tests._acceptance_ingest_support import (
    BRIDGE,
    NEWS_LINK,
    OTTER,
    POCKET_DATE,
    POCKET_TITLE,
    PUBLIC_HOST,
    QUESTION,
    Rig,
    echoing_complete,
    seed_both,
)
from tests._http_access_support import AUD, NOW, OPERATOR, TEAM, claims, jwks, token

rig = _support.rig
pytestmark = _support.pytestmark


# ── clauses 3, 6, 7: applied, semantic, cited ─────────────────────────────────


class TestIngestIsAppliedAndRecalled:
    def test_both_batches_are_applied_within_two_drain_intervals_then_recalled_and_cited(
        self, rig: Rig
    ) -> None:
        # Nothing is in the store until the daemon drains (the verbs never write it).
        assert rig.store_records(mem.INGEST_SCOPE) == []

        intervals = seed_both(rig)

        assert intervals <= 2
        stored = rig.store_records(mem.INGEST_SCOPE)
        assert len(stored) == 2
        assert {r["metadata"]["source"] for r in stored} == {"pocket", "newspaper"}
        assert {r["added_by"] for r in stored} == {"culture-rules"}, "stamped by the verb"

        played = len(rig.endpoint.played)
        answer = rig.app.controls().chat(QUESTION)

        assert answer["ok"] is True, answer
        # The fake model only knows what the prompt carried: its echo is the proof
        # that both facts reached the prompt through recall.
        assert "otter survey moved to thursday" in answer["reply"]
        assert "harbour bridge closes for repairs" in answer["reply"]
        by_source = {s["source"]: s for s in answer["sources"]}
        assert set(by_source) == {"pocket", "newspaper"}
        rec = by_source["pocket"]
        assert (rec["title"], rec["date"], rec["start"]) == (POCKET_TITLE, POCKET_DATE, 65)
        paper = by_source["newspaper"]
        assert (paper["date"], paper["link"]) == ("2026-10-01", NEWS_LINK)
        # ...and the same provenance reached the prompt, as quoted data (c-render funnel).
        prompt = echoing_complete.prompts[-1]
        assert mem.BEGIN_MARK in prompt
        assert POCKET_TITLE in prompt
        assert POCKET_DATE in prompt
        assert "01:05" in prompt
        assert "2026-10-01" in prompt
        assert "city" in prompt
        assert NEWS_LINK in prompt
        assert len(rig.endpoint.played) == played, "a typed turn never reaches the speaker"

    def test_recall_is_semantic_through_the_named_role_and_embeds_only_the_query(
        self, rig: Rig
    ) -> None:
        seed_both(rig)
        assert set(rig.transport.models) == {vectors.EMBED_ROLE} == {"gemma2-embed"}
        assert rig.cache.get(OTTER) is not None, "the drain fills the vector cache when it writes"
        assert rig.cache.get(BRIDGE) is not None, "the drain fills the vector cache when it writes"

        before = len(rig.transport.inputs)
        answer = rig.app.controls().chat(QUESTION)

        assert answer["ok"] is True
        assert len(answer["sources"]) == 2
        assert rig.transport.inputs[before:] == [QUESTION], "a recall embeds exactly the query"
        recall = rig.app.status()["recall"]
        assert recall["embedder"]["role"] == "gemma2-embed"
        assert rig.memory.status()["last_recall_mode"] == "semantic"

    def test_an_unrelated_question_recalls_nothing(self, rig: Rig) -> None:
        seed_both(rig)
        answer = rig.app.controls().chat("completely different subject matter entirely")
        assert answer["ok"] is True
        assert answer["sources"] == []


class TestTalkByVoiceAndByText:
    def test_a_spoken_turn_recalls_and_speaks_a_cited_fact(self, rig: Rig) -> None:
        seed_both(rig)
        rig.events("reply")
        rig.app.run_turn(QUESTION)

        replies = [e.data["text"] for e in rig.events("reply")]
        assert replies
        assert "otter survey moved to thursday" in replies[0]
        assert rig.endpoint.played, "the voice turn was spoken through the host endpoint"
        assert POCKET_TITLE in echoing_complete.prompts[-1]
        assert NEWS_LINK in echoing_complete.prompts[-1]

    def test_a_typed_turn_cites_both_sources(self, rig: Rig) -> None:
        seed_both(rig)
        played = len(rig.endpoint.played)
        answer = rig.app.controls().chat(QUESTION)
        assert answer["ok"] is True
        assert {s["source"] for s in answer["sources"]} == {"pocket", "newspaper"}
        assert len(rig.endpoint.played) == played


# ── clause 2: text behind Access ──────────────────────────────────────────────


class TestTextBehindAccess:
    """The daemon's real chat control behind a real guard and the real verifier.

    Not provable synthetically: Cloudflare itself (the edge adding the
    assertion, the tunnel, DNS) and the real team JWKS.
    """

    def _serve(self, rig: Rig) -> server_module.DashboardServer:
        verifier = access.AccessVerifier(
            TEAM,
            AUD,
            frozenset({OPERATOR}),
            fetch_jwks=lambda: jwks(),
            clock=lambda: float(NOW),
        )
        origin = f"https://{PUBLIC_HOST}"
        guard = guard_module.Guard(
            guard_module.GuardConfig(
                install_secret="synthetic-install-secret",
                allowed_origins=frozenset({origin}),
                public_hostname=PUBLIC_HOST,
            ),
            assertion_verifier=verifier,
        )
        server = server_module.DashboardServer(
            config=server_module.ServerConfig(port=0, wall_clock=lambda: float(NOW)),
            guard=guard,
            bus=rig.bus,
            controls=rig.app.controls(),
        )
        server.start()
        return server

    def _post(self, server: Any, **headers: str) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=15)
        hdrs = {"Host": PUBLIC_HOST, "Content-Type": "application/json", **headers}
        conn.request("POST", "/api/chat", body=json.dumps({"message": QUESTION}), headers=hdrs)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            return response.status, json.loads(raw)
        except ValueError:
            return response.status, {}

    def test_an_operator_assertion_reaches_a_cited_answer_without_the_install_secret(
        self, rig: Rig
    ) -> None:
        seed_both(rig)
        server = self._serve(rig)
        try:
            origin = f"https://{PUBLIC_HOST}"
            status, body = self._post(
                server, Origin=origin, **{"Cf-Access-Jwt-Assertion": token(claims())}
            )
            assert status == 200, (status, body)
            result = body.get("result", body)
            assert {s["source"] for s in result["sources"]} == {"pocket", "newspaper"}

            # No assertion: refused, and the public Host never falls back to nothing.
            status, _ = self._post(server, Origin=origin)
            assert status in (401, 403)
            # Another identity's validly-signed token: refused.
            other = token(claims(email="intruder@example.com"))
            status, _ = self._post(server, Origin=origin, **{"Cf-Access-Jwt-Assertion": other})
            assert status in (401, 403)
            # A cross-site POST carrying a valid assertion: refused (CSRF rule).
            status, _ = self._post(
                server,
                Origin="https://evil.example",
                **{"Cf-Access-Jwt-Assertion": token(claims())},
            )
            assert status in (401, 403)
        finally:
            server.shutdown(2.0)
