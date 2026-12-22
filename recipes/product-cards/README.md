# product-cards

Show shoppers products from your own data in WhatsApp, without a Meta catalog.

Each product gets a photo with its name and price, followed by **View product** if it has a link, or **View details** and **Compare** reply buttons otherwise. If the photo is missing or the upload fails, the shopper gets one text message with the name, price and any product link. Other cards still appear in order.

## Add the tool

Run `socialagent recipe add product-cards` in your project. It copies `tool.py` to `src/tools/product_cards.py` and `skill.md` to `src/skills/product_cards.md`. The recipe is opt-in. It uses the existing notification path and needs no new IAM permissions.

In a Strands project, add this wrapper to `src/tools/__init__.py` and include `show_product_cards` in `socialagent_tools`.

```python
from strands import ToolContext, tool
from src.tools.product_cards import queue_product_cards


@tool(context=True)
async def show_product_cards(products: list[dict], tool_context: ToolContext) -> dict:
    """Show up to three products from the shop's results, in order."""
    return await queue_product_cards(tool_context.invocation_state["phone"], products)
```

Keep the phone in invocation state. In `agent.py`, wrap the agent call once per turn as in the personal-assistant blueprint.

```python
from socialagent_runtime import SocialAgentResponse, socialagent_notify_context

with socialagent_notify_context() as outbound:
    result = agent(payload["prompt"], invocation_state={"phone": payload["phone"]})
return SocialAgentResponse(result=str(result), outbound_messages=outbound)
```

The webhook delivers the queue after the turn. The tool returns the number of products queued. It refuses to run without the context. A bad record raises `ValueError` before any product is uploaded or queued, so the caller can correct it and retry.

## Supply products

Pass one to three records per call. This recipe limits the batch to keep a reply to at most six WhatsApp messages. The project supplies the products and is responsible for checking that the shopper may see them and that the links point to the shop.

```json
[
  {
    "id": "M1",
    "title": "Stoneware mug",
    "price": "12.50",
    "currency": "USD",
    "image_url": "images/mug.jpg",
    "url": "https://example.com/mug"
  }
]
```

- `id`, `title`, `price` and `currency` are required. Use a string for prices when trailing zeros matter. The caption is the title followed by the currency and price on the next line, up to 1,024 characters.
- `url` is an optional HTTPS product page. Without it, an illustrated card uses reply IDs `view_<id>` and `compare_<id>`. Keep the product ID within 248 characters. A tap currently reaches the agent as a label, so in a batch the labels include the product's position.
- `image_url` is optional. Stage the image under `images/` in the stack's media bucket and supply its key. On a shared bucket, pass the stack's prefix as `media_prefix` from the wrapper and keep the record's key relative to that prefix. An `s3://` URI in the same bucket also works if it includes the prefix. The recipe uses `notify.upload_media` and queues the returned WhatsApp media ID. It never fetches remote images or sends a presigned URL.

## Map other field names

The optional [fields.json](fields.json) example maps each card field to a top-level key in a source record. For example, `"title": "name"` reads the title from `product["name"]`. Unmapped fields keep their original names. The default mapping works without a file.

To use the example, copy it from the directory containing this README to `src/tools/product_fields.json`, edit the values for your source, and load it once in `src/tools/__init__.py`.

```python
import json
from pathlib import Path

PRODUCT_FIELDS = json.loads(
    Path(__file__).with_name("product_fields.json").read_text(encoding="utf-8")
)
```

Pass `fields=PRODUCT_FIELDS` to `queue_product_cards` in the wrapper. Keep the mapping and bucket prefix out of the model's arguments. Update the copied skill with the field names your product source returns.
