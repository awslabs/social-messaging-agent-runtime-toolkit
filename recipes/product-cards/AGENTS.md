# Wiring product cards

1. Run `socialagent recipe add product-cards` inside the project. Keep `src/tools/product_cards.py` framework independent. The agent guidance is in `src/skills/product_cards.md`.
2. Register the [Strands wrapper](README.md#add-the-tool) as `show_product_cards` in `src/tools/__init__.py` and add it to `socialagent_tools`. Pass the sender from `tool_context.invocation_state["phone"]`. The model supplies only the product records.
3. Keep the agent call inside `socialagent_notify_context()` and return its queue as `SocialAgentResponse.outbound_messages`. The recipe queues the messages itself. Do not send the return value or open a second queue in the wrapper.
4. For renamed fields, adapt [fields.json](fields.json) in the project and pass the decoded mapping as `fields`. The CLI copies only the tool and skill. Keep the skill in sync with the source.
5. Use the configured media bucket and keys under `images/`. For a shared bucket, pass the stack's prefix from project configuration as `media_prefix`. No new environment reads, IAM grants or catalog integration are needed.

Check one product with a photo and one without. The first queues a captioned image by media ID followed by an action. The second queues plain text. A missing required field must leave the turn's existing queue unchanged.
