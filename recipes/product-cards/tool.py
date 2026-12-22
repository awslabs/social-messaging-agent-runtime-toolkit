# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Queue WhatsApp product cards from records supplied by the project."""

from __future__ import annotations

import logging
from typing import NamedTuple
from urllib.parse import urlsplit

from socialagent_runtime import messages, notify
from socialagent_runtime.config import config

logger = logging.getLogger(__name__)

_REQUIRED = ("id", "title", "price", "currency")
_FIELDS = (*_REQUIRED, "image_url", "url")


class _Card(NamedTuple):
    key: str
    text: dict
    image: dict
    action: dict


def _image_key(source: str, prefix: str) -> str:
    root = f"{prefix}/" if prefix else ""
    key = source.removeprefix(f"s3://{config.media_bucket}/{root}")
    if not key.startswith("images/") or key.endswith("/") or ".." in key or "?" in key:
        return ""
    return root + key


def _prepare(product: dict, fields: dict[str, str], suffix: str, prefix: str) -> _Card:
    if not isinstance(product, dict):
        raise ValueError("Each product must be an object")
    values = {}
    for field in _FIELDS:
        value = product.get(fields.get(field, field))
        if field in ("id", "price") and type(value) in (int, float):
            value = str(value)
        values[field] = value.strip() if isinstance(value, str) else ""
        if field in _REQUIRED and not values[field]:
            raise ValueError(f"Product requires {field}")

    title, product_id, url = values["title"], values["id"], values["url"]
    caption = f"{title}\n{values['currency']} {values['price']}"
    if url:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or any(c.isspace() for c in url)
        ):
            raise ValueError("Product url must be an HTTPS link without credentials")
        action = messages.cta_url(title, "View product", url)
    else:
        # A tap currently returns the label alone. Number choices in a batch
        # so the agent can distinguish them even without the reply id.
        action = messages.buttons(title, ["View details" + suffix, "Compare" + suffix])
        buttons = action["payload"]["interactive"]["action"]["buttons"]
        if len(product_id) > 248:  # "compare_" + id fits a 256-character reply id.
            raise ValueError("Product id exceeds 248 characters")
        buttons[0]["reply"]["id"] = f"view_{product_id}"
        buttons[1]["reply"]["id"] = f"compare_{product_id}"

    text = messages.text(f"{caption}\n{url}" if url else caption)
    image = messages.image("", caption=caption)
    return _Card(_image_key(values["image_url"], prefix), text, image, action)


async def queue_product_cards(
    phone: str,
    products: list[dict],
    *,
    fields: dict[str, str] | None = None,
    media_prefix: str = "",
) -> dict:
    """Queue one to three products inside the entrypoint's notification context.

    The wrapper supplies the sender, optional JSON field mapping and shared
    bucket prefix. Only the products are tool arguments filled by the agent.
    """
    # Outside a turn send_message would invoke the notification Lambda directly.
    if notify._queue.get() is None:
        raise RuntimeError("Run the agent inside socialagent_notify_context()")
    if not isinstance(products, list) or not 1 <= len(products) <= 3:
        raise ValueError("Provide 1-3 products")
    if fields is None:
        fields = {}
    if not isinstance(fields, dict) or any(
        name not in _FIELDS or not isinstance(key, str) or not key.strip()
        for name, key in fields.items()
    ):
        raise ValueError("Map product fields to non-empty source keys")

    # Validate the entire batch first. Retrying a bad second product must
    # never queue the first product twice.
    prefix = media_prefix.strip("/")
    cards = [
        _prepare(product, fields, f" #{i}" if len(products) > 1 else "", prefix)
        for i, product in enumerate(products, 1)
    ]
    for card in cards:
        media_id = ""
        if card.key and config.media_bucket:
            try:
                media_id = await notify.upload_media(config.media_bucket, card.key)
            except Exception:
                logger.warning("Product image upload failed, queuing a text card")
        if not isinstance(media_id, str) or not media_id.strip():
            await notify.send_message(phone, card.text)
            continue

        # The image builder accepts a link. WhatsApp needs the uploaded id
        # instead, and rejects an image containing both.
        image = card.image["payload"]["image"]
        del image["link"]
        image["id"] = media_id
        await notify.send_message(phone, card.image)
        await notify.send_message(phone, card.action)

    return {"queued": len(cards)}
