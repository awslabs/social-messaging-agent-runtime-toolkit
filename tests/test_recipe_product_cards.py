# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise the copied product-cards tool with the runtime's real outbound queue."""

import argparse
import importlib.util
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from socialagent.cli.recipe_cmd import cmd_recipe_add
from socialagent_runtime import notify, socialagent_notify_context

RECIPE = Path(__file__).resolve().parents[1] / "recipes" / "product-cards"
PHONE = "+15555550100"
MUG = {"id": "M1", "title": "Mug", "price": "12.50", "currency": "USD"}


@pytest.fixture
def cards(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cmd_recipe_add(argparse.Namespace(recipe="product-cards"))
    assert (tmp_path / "src/skills/product_cards.md").read_bytes() == (
        RECIPE / "skill.md"
    ).read_bytes()
    spec = importlib.util.spec_from_file_location(
        "product_cards", tmp_path / "src/tools/product_cards.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module, "config", replace(module.config, media_bucket="test-media")
    )
    monkeypatch.setattr(notify, "upload_media", AsyncMock(return_value="media-id"))
    return module


async def test_example_mapping_queues_caption_then_product_link(cards):
    fields = json.loads((RECIPE / "fields.json").read_text(encoding="utf-8"))
    product = {
        "sku": "C1",
        "name": "Cup",
        "amount": 0,
        "currency_code": "USD",
        "image_key": "images/cup.jpg",
        "product_url": "https://example.com/cup",
    }
    with socialagent_notify_context() as queue:
        result = await cards.queue_product_cards(PHONE, [product], fields=fields)

    assert result == {"queued": 1}
    notify.upload_media.assert_awaited_once_with("test-media", "images/cup.jpg")
    assert [(q["operation"], q["phone"]) for q in queue] == [
        ("send_message", PHONE),
        ("send_message", PHONE),
    ]
    assert queue[0]["message"] == {
        "type": "image",
        "payload": {"image": {"id": "media-id", "caption": "Cup\nUSD 0"}},
    }
    action = queue[1]["message"]["payload"]["interactive"]
    assert action["type"] == "cta_url"
    assert action["action"]["parameters"] == {
        "display_text": "View product",
        "url": product["product_url"],
    }


async def test_mixed_batch_keeps_order_and_product_reply_ids(cards):
    mug = dict(MUG, image_url="s3://test-media/shop/images/mug.jpg")
    with socialagent_notify_context() as queue:
        await cards.queue_product_cards(
            PHONE, [dict(MUG, id="C1", title="Cup"), mug], media_prefix="shop/"
        )

    notify.upload_media.assert_awaited_once_with("test-media", "shop/images/mug.jpg")
    text, image, buttons = [q["message"] for q in queue]
    assert text["payload"]["text"]["body"] == "Cup\nUSD 12.50"
    assert image["payload"]["image"]["caption"] == "Mug\nUSD 12.50"
    action = buttons["payload"]["interactive"]["action"]
    assert [b["reply"] for b in action["buttons"]] == [
        {"id": "view_M1", "title": "View details #2"},
        {"id": "compare_M1", "title": "Compare #2"},
    ]


@pytest.mark.parametrize(
    "image",
    [
        None,
        "",
        "voice/mug.jpg",
        "images/../private",
        "images/mug.jpg?signature=example",
        "s3://other-bucket/images/mug.jpg",
        "https://example.com/x",
    ],
)
async def test_missing_or_unusable_image_queues_text_with_link(cards, image):
    product = dict(MUG, image_url=image, url="https://example.com/mug")
    with socialagent_notify_context() as queue:
        await cards.queue_product_cards(PHONE, [product])

    notify.upload_media.assert_not_awaited()
    (item,) = queue
    assert item["message"] == {
        "type": "text",
        "payload": {"text": {"body": "Mug\nUSD 12.50\nhttps://example.com/mug"}},
    }


@pytest.mark.parametrize("failure", ["", RuntimeError("private upload details")])
async def test_upload_failure_affects_only_that_card(cards, failure):
    notify.upload_media.side_effect = [failure, "second-id"]
    with socialagent_notify_context() as queue:
        await cards.queue_product_cards(
            PHONE,
            [
                dict(MUG, image_url="images/mug.jpg"),
                dict(MUG, title="Cup", id="C1", image_url="images/cup.jpg"),
            ],
        )

    first, second, _ = [q["message"] for q in queue]
    assert first["payload"]["text"]["body"] == "Mug\nUSD 12.50"
    assert second["payload"]["image"]["id"] == "second-id"


@pytest.mark.parametrize("field", ["id", "title", "price", "currency"])
async def test_missing_field_rejects_whole_batch_before_upload(cards, field):
    incomplete = dict(MUG, id="C1")
    del incomplete[field]
    with socialagent_notify_context() as queue:
        with pytest.raises(ValueError, match=field):
            await cards.queue_product_cards(
                PHONE, [dict(MUG, image_url="images/mug.jpg"), incomplete]
            )
    assert not queue
    notify.upload_media.assert_not_awaited()


@pytest.mark.parametrize(
    "products, error",
    [
        ([], "1-3"),
        ([MUG] * 4, "1-3"),
        ([dict(MUG, title="  ")], "title"),
        ([dict(MUG, url="file:///mug")], "HTTPS"),
        ([dict(MUG, id="a" * 249)], "248"),
        ([dict(MUG, title="x" * 1024)], "1024"),
    ],
)
async def test_invalid_input_never_queues_a_partial_card(cards, products, error):
    with socialagent_notify_context() as queue:
        with pytest.raises(ValueError, match=error):
            await cards.queue_product_cards(PHONE, products)
    assert not queue
    notify.upload_media.assert_not_awaited()


async def test_typo_in_mapping_is_reported(cards):
    with socialagent_notify_context() as queue:
        with pytest.raises(ValueError, match="fields"):
            await cards.queue_product_cards(PHONE, [MUG], fields={"cost": "amount"})
    assert not queue


async def test_outside_a_turn_cannot_send_immediately(cards, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(notify, "send_message", send)
    with pytest.raises(RuntimeError, match="socialagent_notify_context"):
        await cards.queue_product_cards(PHONE, [dict(MUG, image_url="images/mug.jpg")])
    send.assert_not_awaited()
    notify.upload_media.assert_not_awaited()
