# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dev sentinels for this project's tests, as ``socialagent dev`` sets them.

``agent.py`` loads ``socialagent_runtime.config`` at import, which refuses to
run without ``NOTIFICATION_LAMBDA_ARN``. These values switch the runtime to its
local dev stubs, so a test can import the agent without the stack's settings.
A value already in the environment wins.
"""

import os

_DEV = "__socialagent_dev__"

for _name in (
    "NOTIFICATION_LAMBDA_ARN",
    "STATE_TABLE_NAME",
    "SCHEDULER_ROLE_ARN",
    "MEMORY_ID",
):
    os.environ.setdefault(_name, _DEV)
