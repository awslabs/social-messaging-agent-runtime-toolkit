# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delete all conversations reads every page and says so when events are left behind (#32).

The route read the first 50 actors and the first page of each actor's sessions,
never followed ``nextToken``, and answered 200 whatever happened: a stack with
more users kept their conversations while the console reported success, a failed
``DeleteEvent`` was only logged, and an event whose delete kept failing was
listed again forever, until the Lambda timed out.
"""
import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

REGISTRY = {
    "project": "bot",
    "environment": "dev",
    "region": "us-east-1",
    "outputs": {"memory_id": "bot_dev_memory-xyz"},
}


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


@pytest.fixture
def agentcore(monkeypatch):
    import routes.conversations as conversations

    client = MagicMock()
    client.list_actors.return_value = {"actorSummaries": [{"actorId": "a1"}]}
    client.list_sessions.return_value = {"sessionSummaries": [{"sessionId": "s1"}]}
    client.list_events.return_value = {"events": [{"eventId": "e1"}, {"eventId": "e2"}]}
    monkeypatch.setattr(conversations, "_get_registry", lambda _id: REGISTRY)
    monkeypatch.setattr(conversations.boto3, "client", lambda *a, **k: client)
    return client


def _delete_all() -> tuple[int, dict]:
    import routes.conversations as conversations

    resp = conversations.handle_delete_all_conversations({"id": "bot-dev"}, {})
    return resp["statusCode"], json.loads(resp["body"])


def test_every_event_deleted_is_a_success(agentcore):
    status, body = _delete_all()

    assert status == 200
    assert body == {"deleted": 2, "actors": 1}


def test_actors_are_read_across_pages(agentcore):
    agentcore.list_actors.side_effect = [
        {"actorSummaries": [{"actorId": "a1"}], "nextToken": "t1"},
        {"actorSummaries": [{"actorId": "a2"}]},
    ]

    status, body = _delete_all()

    assert status == 200
    assert body["actors"] == 2
    assert [c.kwargs["actorId"] for c in agentcore.list_sessions.call_args_list] == ["a1", "a2"]
    assert agentcore.list_actors.call_args_list[1].kwargs["nextToken"] == "t1"


def test_sessions_are_read_across_pages(agentcore):
    agentcore.list_sessions.side_effect = [
        {"sessionSummaries": [{"sessionId": "s1"}], "nextToken": "t1"},
        {"sessionSummaries": [{"sessionId": "s2"}]},
    ]

    status, body = _delete_all()

    assert status == 200
    assert body["deleted"] == 4
    assert [c.kwargs["sessionId"] for c in agentcore.list_events.call_args_list] == ["s1", "s2"]


def test_events_are_read_across_pages(agentcore):
    agentcore.list_events.side_effect = [
        {"events": [{"eventId": "e1"}], "nextToken": "t1"},
        {"events": [{"eventId": "e2"}]},
    ]

    status, body = _delete_all()

    assert status == 200
    assert body["deleted"] == 2
    assert agentcore.list_events.call_args_list[1].kwargs["nextToken"] == "t1"


def test_an_event_that_cannot_be_deleted_is_an_error_and_not_listed_again(agentcore):
    agentcore.delete_event.side_effect = _client_error("ThrottlingException")

    status, body = _delete_all()

    assert status == 502
    assert body["deleted"] == 0
    assert body["failed"] == 2
    assert "2 could not be deleted" in body["error"]
    assert "Throttling" not in body["error"]  # the AWS error text stays in the log
    # The first page is read once, not again after every pass.
    assert agentcore.list_events.call_count == 1


def test_a_partial_delete_is_an_error(agentcore):
    agentcore.delete_event.side_effect = [None, _client_error("ThrottlingException")]

    status, body = _delete_all()

    assert status == 502
    assert body["deleted"] == 1
    assert body["failed"] == 1


@pytest.mark.parametrize("call", ["list_actors", "list_sessions", "list_events"])
def test_a_listing_that_fails_is_an_error(agentcore, call):
    getattr(agentcore, call).side_effect = _client_error("ThrottlingException")

    status, body = _delete_all()

    assert status == 502
    assert "could not be listed" in body["error"]


def test_a_failed_session_listing_does_not_stop_the_other_actors(agentcore):
    agentcore.list_actors.return_value = {"actorSummaries": [{"actorId": "a1"}, {"actorId": "a2"}]}
    agentcore.list_sessions.side_effect = [
        _client_error("ThrottlingException"),
        {"sessionSummaries": [{"sessionId": "s1"}]},
    ]

    status, body = _delete_all()

    assert status == 502
    assert body["deleted"] == 2
    assert body["actors"] == 2


def test_a_stack_without_memory_has_nothing_to_delete(agentcore, monkeypatch):
    import routes.conversations as conversations

    monkeypatch.setattr(conversations, "_get_registry", lambda _id: {**REGISTRY, "outputs": {}})

    status, body = _delete_all()

    assert status == 200
    assert body["deleted"] == 0
    agentcore.list_actors.assert_not_called()
