# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Opt-in receipts for successfully sent in-band cards."""

import logging
import re
import time
from collections.abc import Awaitable, Callable


async def record_delivery(
    message: dict, sender: str, put: Callable[[str, str, float, int], Awaitable[None]]
) -> None:
    # Neither the partition nor an arbitrary state key comes from the agent.
    token = message.get("receipt_id")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        return
    try:
        await put(sender, f"delivery#{token}", time.time(), 30)
    except Exception:
        # The send succeeded. Never repeat it because the receipt was lost.
        logging.getLogger(__name__).exception("Could not record queued card delivery")
