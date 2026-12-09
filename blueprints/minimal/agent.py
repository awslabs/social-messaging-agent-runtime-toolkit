# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Minimal echo agent — deployed to AgentCore Runtime via Terraform."""

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from socialagent_runtime import create_memory_client

# Loads the runtime's configuration at start, so a missing NOTIFICATION_LAMBDA_ARN
# stops the agent before it accepts a message, as in the other blueprints.
import socialagent_runtime.config  # noqa: F401

app = BedrockAgentCoreApp()


@app.entrypoint
async def invoke(payload: dict, context: object = None) -> dict:
    """Handle an inbound WhatsApp message."""
    mem = create_memory_client(payload)
    response = f"Echo: {payload['prompt']}"
    mem.log_user_message(payload["prompt"])
    mem.log_assistant_message(response)
    return {"result": response}


# AgentCore runs this file as a script (the Dockerfile's CMD, or the zip's entry
# point); the guard lets a test import it without starting the server.
if __name__ == "__main__":
    app.run()
